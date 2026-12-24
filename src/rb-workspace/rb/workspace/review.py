"""Review: filter funnel, near-duplicate stacks, sessions and per-case verdicts.

Every item is a piece of original evidence. Generated files (transcripts, descriptions, extracted text,
summaries) are folded into the evidence they were made from, so reviewing them counts toward it. A session
is in image mode (a grid of thumbnails) or text mode (a list read through each item's texts).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from rb.workspace import features, hash_sets, settings, texts
from rb.workspace.db import jdump, q, q1, x
from rb.workspace.jobs import JobContext, handler
from rb.workspace.scope import describe, scope_archives, scope_files

Item = dict  # {"sha": evidence (stack representative), "members": [evidence shas]}
MODES = ("image", "text")


@dataclass
class Filter:
    key: str
    label: str
    kind: str  # built-in | plugin
    requires: tuple[str, ...]
    apply: Callable[[list[Item], dict, dict], list[Item]]
    case_only: bool = False
    params: tuple[dict, ...] = ()
    modes: tuple[str, ...] = MODES


def _rep_order(shas: list[str]) -> dict[str, tuple]:
    rows = q("SELECT sha256, coalesce(width*height, 0) AS px, created_at FROM files WHERE sha256 = ANY(:s)", s=shas)
    return {r["sha256"]: (-r["px"], r["created_at"]) for r in rows}


def _merge(items: list[Item], pairs: list[tuple[int, int]]) -> list[Item]:
    """Union-find over item indexes; representative = highest resolution, then earliest."""
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
    groups: dict[int, list[int]] = {}
    for i in range(len(items)):
        groups.setdefault(find(i), []).append(i)
    order = _rep_order([it["sha"] for it in items])
    out = []
    for idxs in groups.values():
        members = [m for i in idxs for m in items[i]["members"]]
        reps = sorted((items[i]["sha"] for i in idxs), key=lambda s: order.get(s, (0, None)))
        rep = reps[0]
        out.append({"sha": rep, "members": [rep] + [m for m in members if m != rep]})
    pos = {it["sha"]: i for i, it in enumerate(items)}
    out.sort(key=lambda it: min(pos.get(m, 1 << 30) for m in it["members"]))
    return out


def _dedup_pdq(items, ctx, p):
    thr = settings.thresholds()
    reps = [it["sha"] for it in items]
    rows = q("SELECT sha256, bits::text AS b, quality FROM fv_pdq WHERE sha256 = ANY(:s)", s=reps)
    rows = [r for r in rows if r["quality"] >= thr["pdq_min_quality"]]
    if len(rows) < 2:
        return items
    idx = {it["sha"]: i for i, it in enumerate(items)}
    bits = np.array([[c == "1" for c in r["b"]] for r in rows], dtype=bool)
    packed = np.packbits(bits, axis=1)
    pop = np.unpackbits(np.arange(256, dtype=np.uint8)[:, None], axis=1).sum(1)
    pairs = []
    for i in range(len(rows)):
        d = pop[np.bitwise_xor(packed[i + 1 :], packed[i])].sum(1)
        for j in np.nonzero(d <= thr["pdq_max_distance"])[0]:
            pairs.append((idx[rows[i]["sha256"]], idx[rows[i + 1 + j]["sha256"]]))
    return _merge(items, pairs)


def _dedup_semantic(items, ctx, p):
    thr = float(settings.get("thr.semantic_duplicate"))
    reps = [it["sha"] for it in items]
    rows = q("SELECT sha256, emb::text AS e FROM fv_semantic WHERE sha256 = ANY(:s)", s=reps)
    if len(rows) < 2:
        return items
    idx = {it["sha"]: i for i, it in enumerate(items)}
    m = np.array([json.loads(r["e"]) for r in rows], dtype=np.float32)
    sims = m @ m.T
    ii, jj = np.nonzero(np.triu(sims >= thr, k=1))
    pairs = [(idx[rows[i]["sha256"]], idx[rows[j]["sha256"]]) for i, j in zip(ii, jj)]
    return _merge(items, pairs)


def _unreviewed(items, ctx, p):
    decided = {r["sha256"] for r in q("SELECT sha256 FROM verdicts WHERE case_id = :c", c=ctx["case_id"])}
    return [it for it in items if it["sha"] not in decided]


def _with_feature_status(items, feature, statuses=("done",)):
    rows = q(
        "SELECT sha256 FROM file_features WHERE feature = :f AND status = ANY(:st) AND sha256 = ANY(:s)",
        f=feature, st=list(statuses), s=[it["sha"] for it in items],
    )
    ok = {r["sha256"] for r in rows}
    return [it for it in items if it["sha"] in ok]


def _has_faces(items, ctx, p):
    return _with_feature_status(items, "faces")


def _likely_fake(items, ctx, p):
    rows = q(
        "SELECT sha256 FROM file_features WHERE feature='deepfake' AND status='done' AND payload->>'prediction' <> 'likely real' AND sha256 = ANY(:s)",
        s=[it["sha"] for it in items],
    )
    ok = {r["sha256"] for r in rows}
    return [it for it in items if it["sha"] in ok]


def _visual_only(items, ctx, p):
    return _media(items, ctx, {"kinds": ["image", "video"]})


def _media(items, ctx, p):
    kinds = p.get("kinds") or ["image"]
    rows = q("SELECT sha256 FROM files WHERE media_kind = ANY(:k) AND sha256 = ANY(:s)", k=kinds, s=[it["sha"] for it in items])
    ok = {r["sha256"] for r in rows}
    return [it for it in items if it["sha"] in ok]


def _deleted(items, ctx, p):
    rows = q(
        "SELECT DISTINCT sha256 FROM archive_files WHERE deleted_state IS NOT NULL AND deleted_state <> 'Intact' AND sha256 = ANY(:s)",
        s=[it["sha"] for it in items],
    )
    ok = {r["sha256"] for r in rows}
    return [it for it in items if it["sha"] in ok]


def _hide_known(items, ctx, p):
    known = hash_sets.known([it["sha"] for it in items])
    return [it for it in items if it["sha"] not in known]


def _found_by_run(items, ctx, p):
    if not p.get("job_id"):
        return items
    found = [r["sha256"] for r in q("SELECT sha256 FROM job_results WHERE job_id = :j", j=int(p["job_id"]))]
    ok = {e for evs in texts.roots(found).values() for e in evs}  # a hit in a transcript counts for its recording
    return [it for it in items if it["sha"] in ok]


# --- text mode -----------------------------------------------------------------
def _texts_of(ctx: dict, shas: list[str]) -> dict[str, list[dict]]:
    cache = ctx.setdefault("texts", {})
    missing = [s for s in shas if s not in cache]
    if missing:
        cache.update(texts.texts_for(missing))
    return {s: cache[s] for s in shas}


def _content(ctx: dict, sha: str) -> str:
    cache = ctx.setdefault("content", {})
    if sha not in cache:
        cache[sha] = texts.read_text(sha, 50_000)[0]
    return cache[sha]


def _skip_empty(items, ctx, p):
    tx = _texts_of(ctx, [it["sha"] for it in items])
    return [it for it in items if any(not texts.is_empty(_content(ctx, t["sha"])) for t in tx[it["sha"]])]


def _dedup_text(items, ctx, p):
    """Stack evidence whose main text is the same once case and whitespace are ignored."""
    tx = _texts_of(ctx, [it["sha"] for it in items])
    first: dict[str, int] = {}
    pairs = []
    for i, it in enumerate(items):
        if not tx[it["sha"]]:
            continue
        norm = texts.normalized(_content(ctx, tx[it["sha"]][0]["sha"]))
        if not norm:
            continue
        if norm in first:
            pairs.append((first[norm], i))
        else:
            first[norm] = i
    return _merge(items, pairs) if pairs else items


def _has_pii(items, ctx, p):
    tx = _texts_of(ctx, [it["sha"] for it in items])
    shas = sorted({t["sha"] for it in items for t in tx[it["sha"]]})
    have = {r["sha256"]: r["status"] for r in q(
        "SELECT sha256, status FROM file_features WHERE feature = 'pii' AND sha256 = ANY(:s)", s=shas)}
    missing = [s for s in shas if s not in have]
    if missing:  # texts outside the prepared scope (e.g. reviewing an archive whose transcripts live in a derived archive)
        features.compute("pii", [{"sha256": s, "media_kind": "text"} for s in missing])
        have.update({r["sha256"]: r["status"] for r in q(
            "SELECT sha256, status FROM file_features WHERE feature = 'pii' AND sha256 = ANY(:s)", s=missing)})
    return [it for it in items if any(have.get(t["sha"]) == "done" for t in tx[it["sha"]])]


FILTERS: dict[str, Filter] = {
    f.key: f
    for f in [
        Filter("unreviewed", "Unreviewed only", "built-in", (), _unreviewed, case_only=True),
        Filter("hide_known", "Filter out known material (hash sets)", "built-in", (), _hide_known),
        Filter("images_only", "Images only", "built-in", (), _media, modes=("image",)),
        Filter("visual_only", "Images and videos only", "built-in", (), _visual_only, modes=("image",)),
        Filter("skip_empty", "Skip empty text", "built-in", (), _skip_empty, modes=("text",)),
        Filter("dedup_text", "Deduplicate identical text", "built-in", (), _dedup_text, modes=("text",)),
        Filter("has_pii", "Contains personal identifiers", "plugin", ("pii",), _has_pii, modes=("text",)),
        Filter("dedup_pdq", "Deduplicate by PDQ hash", "plugin", ("pdq",), _dedup_pdq, modes=("image",)),
        Filter("dedup_semantic", "Deduplicate by semantic hash", "plugin", ("semantic",), _dedup_semantic, modes=("image",)),
        Filter("has_faces", "Has faces", "plugin", ("faces",), _has_faces, modes=("image",)),
        Filter("likely_fake", "Likely manipulated (deepfake score)", "plugin", ("deepfake",), _likely_fake, modes=("image",)),
        Filter("deleted", "Deleted on device (UFDR)", "built-in", (), _deleted),
        Filter("found_by", "Found by an Investigate run", "built-in", (), _found_by_run,
               params=({"key": "job_id", "label": "Investigate run"},)),
    ]
}


def _evidence(scope: dict) -> list[str]:
    """Original evidence in scope, in archive then path order; generated files count as their sources."""
    files = scope_files(scope)
    order = {a["id"]: i for i, a in enumerate(scope_archives(scope))}
    paths = {
        r["sha256"]: r["rel_path"]
        for r in q("SELECT DISTINCT ON (sha256) sha256, rel_path FROM archive_files WHERE sha256 = ANY(:s) ORDER BY sha256, id",
                   s=[f["sha256"] for f in files])
    }
    files.sort(key=lambda f: (order.get(f["archive_id"], 0), paths.get(f["sha256"], "")))
    rmap = texts.roots([f["sha256"] for f in files])
    return list(dict.fromkeys(e for f in files for e in rmap[f["sha256"]]))


def _initial(scope: dict, ctx: dict) -> list[Item]:
    ev = _evidence(scope)
    if ctx["mode"] == "text" and not ctx.get("include_textless"):
        tx = _texts_of(ctx, ev)
        ev = [e for e in ev if tx[e]]
    return [{"sha": e, "members": [e]} for e in ev]


def _ctx(scope: dict, mode: str = "image", include_textless: bool = False) -> dict:
    if mode not in MODES:
        raise ValueError(f"unknown review mode {mode}")
    return {"case_id": scope["id"] if scope["kind"] == "case" else None, "mode": mode, "include_textless": include_textless}


def _textless(ctx: dict, ev: list[str]) -> dict:
    """Evidence with no text yet, by kind, with the Transform that would give it one."""
    tx = _texts_of(ctx, ev)
    none = [e for e in ev if not tx[e]]
    kinds: dict[str, int] = {}
    for r in q("SELECT media_kind, count(*) AS n FROM files WHERE sha256 = ANY(:s) GROUP BY media_kind", s=none):
        kinds[r["media_kind"]] = r["n"]
    hints = [{"kind": k, "n": n, "transform": texts.TEXT_TRANSFORM[k][0], "title": texts.TEXT_TRANSFORM[k][1]}
             for k, n in sorted(kinds.items(), key=lambda kv: -kv[1]) if k in texts.TEXT_TRANSFORM]
    return {"n": len(none), "by_kind": kinds, "hints": hints}


def funnel(scope: dict, filters: list[dict], mode: str = "image", include_textless: bool = False) -> dict:
    """filters: [{"key":..., "params": {...}}] in order."""
    ctx = _ctx(scope, mode, include_textless)
    items = _initial(scope, ctx)
    start = len(items)
    textless = _textless(ctx, _evidence(scope)) if mode == "text" else None
    out = []
    for f in filters:
        spec = FILTERS[f["key"]]
        if (spec.case_only and scope["kind"] != "case") or mode not in spec.modes:
            continue
        pl = features.plan(list(spec.requires), scope) if spec.requires else None
        ready = not (pl and pl["needs_prep"])
        prep = []
        if pl:
            for g in pl["groups"]:
                for s in g["steps"]:
                    prep.append({"archive": g["archive"]["label"], "label": s["label"], "missing": s["missing"], "eta_s": s["eta_s"]})
            ready_archives = [g["archive"]["label"] for g in pl["groups"] if not g["steps"] and g["ready"]]
        else:
            ready_archives = []
        if ready:
            items = spec.apply(items, ctx, f.get("params") or {})
        out.append({
            "key": spec.key, "label": spec.label, "ready": ready, "count_after": len(items) if ready else None,
            "prep": prep, "ready_archives": ready_archives,
            "prep_eta_s": round(sum(p["eta_s"] for p in prep), 1),
        })
    return {"start": start, "steps": out, "final": len(items), "label": describe(scope), "mode": mode, "textless": textless}


def active_filters(scope: dict, filters: list[dict], mode: str) -> list[dict]:
    """The chosen filters that apply to this scope and mode."""
    out = []
    for f in filters:
        spec = FILTERS[f["key"]]
        if (spec.case_only and scope["kind"] != "case") or mode not in spec.modes:
            continue
        out.append(f)
    return out


def build_items(scope: dict, filters: list[dict], stack: bool, mode: str = "image", include_textless: bool = False) -> list[Item]:
    ctx = _ctx(scope, mode, include_textless)
    items = _initial(scope, ctx)
    for f in active_filters(scope, filters, mode):
        spec = FILTERS[f["key"]]
        if spec.key.startswith("dedup") and not stack:
            items = [{"sha": it["sha"], "members": [it["sha"]]} for it in spec.apply(items, ctx, f.get("params") or {})]
        else:
            items = spec.apply(items, ctx, f.get("params") or {})
    if mode == "text":
        _attach_texts(items, ctx, filters)
    return items


def _search_hits(filters: list[dict]) -> dict[str, dict]:
    """For a review narrowed to a Search Text run: the passage that matched, per piece of evidence."""
    job_id = next(((f.get("params") or {}).get("job_id") for f in filters if f["key"] == "found_by"), None)
    if not job_id:
        return {}
    job = q1("SELECT id, tool_key, params FROM jobs WHERE id = :j", j=int(job_id))
    if not job or job["tool_key"] != "search_text":
        return {}
    query = ((job["params"] or {}).get("params") or {}).get("query")
    rows = q("SELECT sha256, score, payload FROM job_results WHERE job_id = :j ORDER BY score DESC", j=job["id"])
    rmap = texts.roots([r["sha256"] for r in rows])
    hits: dict[str, dict] = {}
    for r in rows:
        for e in rmap[r["sha256"]]:
            hits.setdefault(e, {"job_id": job["id"], "text_sha": r["sha256"], "score": r["score"], "query": query,
                                "snippet": (r["payload"] or {}).get("snippet")})
    return hits


def _attach_texts(items: list[Item], ctx: dict, filters: list[dict]) -> None:
    """Store each item's texts with a snippet, so the list renders without reading files."""
    tx = _texts_of(ctx, [it["sha"] for it in items])
    hits = _search_hits(filters)
    for it in items:
        it["texts"] = [{"sha": t["sha"], "via": t["via"], "label": t["label"], "model": t["model"],
                        "snippet": texts.snippet(_content(ctx, t["sha"]))} for t in tx[it["sha"]]]
        if it["sha"] in hits:
            it["hit"] = hits[it["sha"]]


def create_session(scope: dict, filters: list[dict], stack: bool, mode: str = "image", include_textless: bool = False) -> int:
    items = build_items(scope, filters, stack, mode, include_textless)
    row = q1(
        "INSERT INTO review_sessions(scope, case_id, filters, stack, items, mode, options) "
        "VALUES (CAST(:s AS jsonb), :c, CAST(:f AS jsonb), :st, CAST(:i AS jsonb), :m, CAST(:o AS jsonb)) RETURNING id",
        s=jdump(scope), c=scope["id"] if scope["kind"] == "case" else None, f=jdump(active_filters(scope, filters, mode)),
        st=stack, i=jdump(items), m=mode, o=jdump({"include_textless": include_textless}),
    )
    return row["id"]  # type: ignore[index]


def result_matches(job: dict) -> dict[str, dict]:
    """What a search found, best first: original file → why it's there, in words.
    {"how": [...], "note": ..., "query": the picture it matched, "hits": passages}. A hit in a transcript counts for its recording."""
    from rb.workspace import guided_tools as gt

    rows = q("SELECT r.sha256, r.signals, r.payload, coalesce((SELECT af.rel_path FROM archive_files af WHERE af.sha256 = r.sha256 ORDER BY af.id LIMIT 1), '') AS path "
             "FROM job_results r WHERE r.job_id = :j ORDER BY r.rank", j=job["id"])
    rmap = texts.roots([r["sha256"] for r in rows])
    out: dict[str, dict] = {}
    for r in rows:
        p = r["payload"] or {}
        if job["tool_key"] == "closest_matches":
            m = {"how": [label for k, label in gt.CLOSEST.items() if k in (r["signals"] or {})]}
        elif p.get("prediction") in gt.AI_SIGNS:
            label, why = gt.AI_SIGNS[p["prediction"]]
            m = {"how": [label], "note": f"{why} Score for “generated or edited”: {round(100 * (1 - p['real_confidence']))} out of 100."}
        elif p.get("hits"):
            name = r["path"].split("/")[-1]
            m = {"how": list(dict.fromkeys(h["label"] for h in p["hits"])),
                 "hits": [{**h, "sha256": r["sha256"], "file": name, "id": f"{r['sha256'][:16]}:{h['sign']}:{h['text'][:80]}"} for h in p["hits"]]}
        else:
            m = {"how": [p["how"]] if p.get("how") else [], "query": p.get("query")}
        for e in rmap[r["sha256"]]:
            if e in out:  # several texts of one recording
                out[e]["hits"] = [*(out[e].get("hits") or []), *(m.get("hits") or [])]
                out[e]["how"] = list(dict.fromkeys(out[e]["how"] + m["how"]))
            else:
                out[e] = dict(m)
    return out


def session_for_results(case_id: int, job_id: int | None = None, shas: list[str] | None = None, mode: str = "image", verdicts: bool = True,
                        options: dict | None = None) -> int:
    """A review of what a search found, or of these files, in that order. Every file shows why it's there.

    verdicts: the files are this case's, so they can be categorized. Otherwise the review is for looking and tagging, and
    can hold files of other cases.
    options: title; labels (other words for the categories); reference ({"caption", "sha" or "src"}: a picture shown next to
    each one, instead of the one it matched); picks (the list in a guided workflow that chosen passages go to);
    tucked ({"shas", "label"}: files left out until the reviewer asks to see them); search ({"key", "step", "done"}: offers to search
    for the ticked files, saved in the workflow as key, in that step); picked (files ticked to begin with); new (files
    marked New, because the search before didn't find them).
    """
    matches: dict[str, dict] = {}
    if job_id:
        job = q1("SELECT id, tool_key FROM jobs WHERE id = :j", j=job_id)
        if not job:
            raise KeyError(f"job {job_id}")
        matches = result_matches(job)
    want = list(matches) if shas is None else shas
    scope: dict = {"kind": "case", "id": case_id} if verdicts else {"kind": "all", "id": 0}
    have = {r["sha256"] for r in q("SELECT DISTINCT sha256 FROM archive_files WHERE sha256 = ANY(:s) AND archive_id = ANY(:a)",
                                   s=want, a=[a["id"] for a in scope_archives(scope)])}
    items = [{"sha": s, "members": [s], "match": matches.get(s)} for s in want if s in have]
    if mode == "text":
        _attach_texts(items, _ctx(scope, mode, True), [])
        for it in items:
            if hits := (it["match"] or {}).get("hits"):
                it["hit"] = {"job_id": job_id, "text_sha": hits[0]["sha256"], "score": None, "query": None, "snippet": hits[0]["text"]}
    row = q1(
        "INSERT INTO review_sessions(scope, case_id, filters, stack, items, mode, options) "
        "VALUES (CAST(:s AS jsonb), :c, '[]', false, CAST(:i AS jsonb), :m, CAST(:o AS jsonb)) RETURNING id",
        s=jdump(scope), c=case_id if verdicts else None, i=jdump(items), m=mode, o=jdump({"results": True, **(options or {})}),
    )
    return row["id"]  # type: ignore[index]


def session_for_archive(aid: int, mode: str = "image") -> dict:
    """A browse-and-tag review of one data archive, opened straight from its ⋮ menu (Configure in it changes the settings).

    A transformation is read in text mode, starting on its kind of text. An original archive opens in the given mode (the
    one last used on the Review page); in text mode its files without text are listed too, so the whole archive shows.
    """
    a = q1("SELECT id, kind, transform_key FROM archives WHERE id = :a AND status <> 'deleting'", a=aid)
    if not a:
        raise KeyError(f"data archive {aid}")
    via = texts.VIA.get(a["transform_key"] or "") if a["kind"] == "derived" else None
    mode = "text" if via else (mode if mode in MODES else "image")
    sid = create_session({"kind": "archive", "id": aid}, [], True, mode, include_textless=mode == "text" and not via)
    return {"session_id": sid, "vias": [via] if via else None, "mode": mode, "browse_only": True}


def transform_archives(job: dict) -> list[int]:
    """The derived archives a Transform run created or extended that still exist (none once they are deleted)."""
    s = job.get("result_summary") or {}
    ids = s.get("derived_ids")
    if ids is None and s.get("derived"):  # runs from before the ids were recorded
        ids = [r["id"] for r in q("SELECT id FROM archives WHERE label = ANY(:l)", l=s["derived"])]
    if not ids:
        return []
    return [r["id"] for r in q("SELECT id FROM archives WHERE id = ANY(:i) AND status <> 'deleting' ORDER BY id", i=ids)]


def session_for_transform(job: dict, open_case: int | None = None) -> dict:
    """A text review of what a Transform run generated: the original files, read through the new text.

    Verdicts need a case, so this is the run's case (or the open case) narrowed to the archives the run created or
    extended; without one, a browse-and-tag review of the new archive. Returns the session and the kind of text
    to show first ("Text from").
    """
    s = job.get("result_summary") or {}
    ids = transform_archives(job)
    if not ids:
        raise ValueError("The archives this run created are no longer available")
    key = s.get("transform") or (job.get("params") or {}).get("transform")
    run_scope = job.get("scope") or {}

    def holds_all(case_id: int) -> bool:
        row = q1("SELECT count(*) AS n FROM case_archives WHERE case_id = :c AND archive_id = ANY(:i)", c=case_id, i=ids)
        return bool(row and row["n"] == len(ids))

    case_id = None
    if run_scope.get("kind") == "case" and holds_all(int(run_scope["id"])):
        case_id = int(run_scope["id"])
    elif open_case and holds_all(int(open_case)):
        case_id = int(open_case)
    if case_id:
        scope = {"kind": "case", "id": case_id, "archives": ids}
    elif len(ids) == 1:
        scope = {"kind": "archive", "id": ids[0]}
    else:
        scope = run_scope  # e.g. a tag spanning several archives, outside any case
    sid = create_session(scope, [], True, "text")
    via = texts.VIA.get(key or "")
    return {"session_id": sid, "vias": [via] if via else None, "browse_only": case_id is None}


@handler("review_prepare")
def run_review_prepare(ctx: JobContext) -> dict:
    scope = ctx.scope or {}
    mode = ctx.params.get("mode", "image")
    filters = active_filters(scope, ctx.params["filters"], mode)
    required = sorted({r for f in filters for r in FILTERS[f["key"]].requires})
    pl = features.plan(required, scope)
    features.run_prepare(ctx, pl, scope)
    step = ctx.add_step("Build review set", group="Review")
    ctx.start(step, total=1)
    sid = create_session(scope, filters, ctx.params.get("stack", True), mode, bool(ctx.params.get("include_textless")))
    ctx.finish(step)
    return {"session_id": sid, "message": "Review is ready"}


def session_items(sid: int, status: str = "all", archives: list[int] | None = None, vias: list[str] | None = None, only_case: bool = False,
                  tucked: bool = False) -> dict:
    """The session's items for display. archives / vias: None = no filter, [] = nothing selected.
    only_case: leave out copies in archives that aren't in the session's case, so other cases are never named.
    tucked: include the files that the session leaves out until asked (options.tucked)."""
    s = q1("SELECT * FROM review_sessions WHERE id = :i", i=sid)
    if s is None:
        raise KeyError(sid)
    items: list[Item] = s["items"]
    mode = s.get("mode") or "image"
    case_id = s["case_id"]
    shas = [m for it in items for m in it["members"]]
    copies = q(
        "SELECT af.sha256, af.archive_id, a.label, af.rel_path, af.device_path FROM archive_files af JOIN archives a ON a.id = af.archive_id "
        "WHERE af.sha256 = ANY(:s) ORDER BY af.id",
        s=shas,
    )
    if only_case and case_id:
        mine = {r["archive_id"] for r in q("SELECT archive_id FROM case_archives WHERE case_id = :c", c=case_id)}
        copies = [c for c in copies if c["archive_id"] in mine]
    by_sha: dict[str, list[dict]] = {}
    for c in copies:
        by_sha.setdefault(c["sha256"], []).append(c)
    verdicts = {}
    if case_id:
        verdicts = {r["sha256"]: r for r in q("SELECT * FROM verdicts WHERE case_id = :c AND sha256 = ANY(:s)", c=case_id, s=shas)}
    meta = {r["sha256"]: r for r in q("SELECT sha256, media_kind, ext FROM files WHERE sha256 = ANY(:s)", s=shas)}
    tags: dict[str, list[str]] = {}
    for r in q("SELECT ft.sha256, t.name FROM file_tags ft JOIN tags t ON t.id = ft.tag_id WHERE ft.sha256 = ANY(:s) ORDER BY t.name", s=shas):
        tags.setdefault(r["sha256"], []).append(r["name"])
    out = []
    counts = {"all": 0, "unreviewed": 0, "reviewed": 0}
    via_counts: dict[str, int] = {}
    away, n_tucked = set(((s.get("options") or {}).get("tucked") or {}).get("shas") or []), 0
    for it in items:
        cps = by_sha.get(it["sha"], [])
        if archives is not None and not any(c["archive_id"] in archives for c in cps):
            continue
        if it["sha"] in away:
            n_tucked += 1
            if not tucked:
                continue
        tlist = it.get("texts") or []
        if mode == "text":
            for via in {t["via"] for t in tlist} or {texts.NO_TEXT}:
                via_counts[via] = via_counts.get(via, 0) + 1
            if vias is not None:
                shown = [t for t in tlist if t["via"] in vias]
                if not shown and not (not tlist and texts.NO_TEXT in vias):
                    continue
                tlist = shown
        v = verdicts.get(it["sha"])
        st = "reviewed" if v else "unreviewed"
        counts["all"] += 1
        counts[st] += 1
        if status != "all" and status != st:
            continue
        first = cps[0] if cps else {}
        out.append({
            "sha": it["sha"],
            "members": it["members"],
            "name": (first.get("rel_path") or "").split("/")[-1],
            "archive": first.get("label"),
            "n_copies": len(cps),
            "media_kind": meta.get(it["sha"], {}).get("media_kind"),
            "verdict": v["category"] if v else None,
            "propagated": bool(v and v["propagated_from"]),
            "texts": tlist,
            "hit": it.get("hit"),
            "match": it.get("match"),
            "tags": tags.get(it["sha"], []),
        })
    arch = [{"id": i, "label": n} for i, n in sorted({(c["archive_id"], c["label"]) for c in copies})]
    order = texts.VIA_ORDER + [texts.NO_TEXT]
    return {
        "session": {"id": s["id"], "scope": s["scope"], "case_id": case_id, "filters": s["filters"], "stack": s["stack"],
                    "label": (s.get("options") or {}).get("title") or describe(s["scope"]), "browse_only": case_id is None, "mode": mode, "options": s.get("options") or {}},
        "items": out, "counts": counts, "n_tucked": n_tucked, "archives": arch,
        "vias": [{"via": v, "n": via_counts[v]} for v in sorted(via_counts, key=lambda v: order.index(v) if v in order else len(order))],
    }


_SOURCE = {  # how the reviewer could have checked the evidence itself
    "image": ("image", "viewed"),
    "audio": ("audio", "played"),
    "video": ("video", "played"),
    "document": ("original document", "opened"),
    "text": ("text itself", "read"),
}


def basis_text(basis: dict | None, propagated_from: str | None = None) -> str | None:
    """How a verdict was reached, in words: e.g. "Decided from the description (moondream); image not viewed"."""
    if propagated_from:
        return f"Propagated from the stack representative {propagated_from[:12]}…"
    if not basis:
        return None
    via, kind, seen = basis.get("via"), basis.get("source_kind"), bool(basis.get("source_viewed"))
    if via == "image":
        return "Decided from the image" + ("" if seen else " while it was blurred")
    if via in ("audio", "video", "document") or (via == kind and kind in _SOURCE):
        noun, verb = _SOURCE.get(via, (via, "checked"))
        return f"Decided from the {noun}" if seen else f"Decided without the {noun} being {verb}"
    if via in (None, texts.OWN_TEXT):
        return "Decided from the text"
    model = f" ({texts.model_tag(basis['model'])})" if basis.get("model") else ""
    out = f"Decided from the {str(via).lower()}{model}"
    if kind in _SOURCE:
        noun, verb = _SOURCE[kind]
        out += f"; {noun} {'also ' if seen else 'not '}{verb}"
    return out


def set_verdict(case_id: int, sha: str, category: int | None, note: str | None, members: list[str] | None, reviewer: str | None,
                basis: dict | None = None) -> None:
    """basis: what the decision was made from, e.g. {"via": "Description", "model": …, "source_kind": "image", "source_viewed": False}."""
    reviewer = reviewer or settings.get("reviewer_name") or None
    cur = q1("SELECT * FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=sha)
    if category is None and note is not None and cur:
        x("UPDATE verdicts SET note=:n, decided_at=now() WHERE case_id=:c AND sha256=:s", n=note, c=case_id, s=sha)
    else:
        x(
            "INSERT INTO verdicts(case_id, sha256, category, note, reviewer, propagated_from, basis) "
            "VALUES (:c, :s, :cat, coalesce(:n, ''), :r, NULL, CAST(:b AS jsonb)) "
            "ON CONFLICT (case_id, sha256) DO UPDATE SET category = coalesce(EXCLUDED.category, verdicts.category), "
            "note = coalesce(:n, verdicts.note), reviewer = EXCLUDED.reviewer, decided_at = now(), propagated_from = NULL, "
            "basis = CASE WHEN EXCLUDED.category IS NULL THEN verdicts.basis ELSE EXCLUDED.basis END",
            c=case_id, s=sha, cat=category, n=note, r=reviewer, b=jdump(basis) if basis else None,
        )
    v = q1("SELECT * FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=sha)
    x(
        "INSERT INTO verdict_history(case_id, sha256, category, note, reviewer, basis) VALUES (:c, :s, :cat, :n, :r, CAST(:b AS jsonb))",
        c=case_id, s=sha, cat=v["category"], n=v["note"], r=reviewer, b=jdump(v["basis"]) if v["basis"] else None,  # type: ignore[index]
    )
    if category is not None and members:
        for m in members:
            if m == sha:
                continue
            own = q1("SELECT propagated_from FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=m)
            if own and own["propagated_from"] is None:
                continue  # an individual verdict overrides propagation
            x(
                "INSERT INTO verdicts(case_id, sha256, category, reviewer, propagated_from) VALUES (:c, :s, :cat, :r, :p) "
                "ON CONFLICT (case_id, sha256) DO UPDATE SET category=EXCLUDED.category, reviewer=EXCLUDED.reviewer, "
                "propagated_from=EXCLUDED.propagated_from, decided_at=now()",
                c=case_id, s=m, cat=category, r=reviewer, p=sha,
            )
            x(
                "INSERT INTO verdict_history(case_id, sha256, category, reviewer, propagated_from) VALUES (:c, :s, :cat, :r, :p)",
                c=case_id, s=m, cat=category, r=reviewer, p=sha,
            )


def clear_verdict(case_id: int, sha: str) -> None:
    x("DELETE FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=sha)
    x("INSERT INTO verdict_history(case_id, sha256, category, note) VALUES (:c, :s, NULL, 'cleared')", c=case_id, s=sha)

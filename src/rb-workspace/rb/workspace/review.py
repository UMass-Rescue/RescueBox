"""Review: filter funnel, near-duplicate stacks, sessions and per-case verdicts."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from rb.workspace import features, settings
from rb.workspace.db import jdump, q, q1, x
from rb.workspace.jobs import JobContext, handler
from rb.workspace.scope import describe, scope_archives, scope_files

Item = dict  # {"sha": rep, "members": [shas]}


@dataclass
class Filter:
    key: str
    label: str
    kind: str  # built-in | plugin
    requires: tuple[str, ...]
    apply: Callable[[list[Item], dict, dict], list[Item]]
    case_only: bool = False
    params: tuple[dict, ...] = ()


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


def _found_by_run(items, ctx, p):
    if not p.get("job_id"):
        return items
    ok = {r["sha256"] for r in q("SELECT sha256 FROM job_results WHERE job_id = :j", j=int(p["job_id"]))}
    return [it for it in items if it["sha"] in ok]


FILTERS: dict[str, Filter] = {
    f.key: f
    for f in [
        Filter("unreviewed", "Unreviewed only", "built-in", (), _unreviewed, case_only=True),
        Filter("images_only", "Images only", "built-in", (), _media),
        Filter("dedup_pdq", "Deduplicate by PDQ hash", "plugin", ("pdq",), _dedup_pdq),
        Filter("dedup_semantic", "Deduplicate by semantic hash", "plugin", ("semantic",), _dedup_semantic),
        Filter("has_faces", "Has faces", "plugin", ("faces",), _has_faces),
        Filter("likely_fake", "Likely manipulated (deepfake score)", "plugin", ("deepfake",), _likely_fake),
        Filter("deleted", "Deleted on device (UFDR)", "built-in", (), _deleted),
        Filter("found_by", "Found by an Investigate run", "built-in", (), _found_by_run,
               params=({"key": "job_id", "label": "Investigate run"},)),
    ]
}


def _initial(scope: dict) -> list[Item]:
    files = scope_files(scope)
    order = {a["id"]: i for i, a in enumerate(scope_archives(scope))}
    paths = {
        r["sha256"]: r["rel_path"]
        for r in q("SELECT DISTINCT ON (sha256) sha256, rel_path FROM archive_files WHERE sha256 = ANY(:s) ORDER BY sha256, id",
                   s=[f["sha256"] for f in files])
    }
    files.sort(key=lambda f: (order.get(f["archive_id"], 0), paths.get(f["sha256"], "")))
    return [{"sha": f["sha256"], "members": [f["sha256"]]} for f in files]


def _ctx(scope: dict) -> dict:
    return {"case_id": scope["id"] if scope["kind"] == "case" else None}


def funnel(scope: dict, filters: list[dict]) -> dict:
    """filters: [{"key":..., "params": {...}}] in order."""
    items = _initial(scope)
    ctx = _ctx(scope)
    out = []
    for f in filters:
        spec = FILTERS[f["key"]]
        if spec.case_only and scope["kind"] != "case":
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
    return {"start": len(_initial(scope)), "steps": out, "final": len(items), "label": describe(scope)}


def build_items(scope: dict, filters: list[dict], stack: bool) -> list[Item]:
    items = _initial(scope)
    ctx = _ctx(scope)
    for f in filters:
        spec = FILTERS[f["key"]]
        if spec.case_only and scope["kind"] != "case":
            continue
        if spec.key.startswith("dedup") and not stack:
            items = [{"sha": it["sha"], "members": [it["sha"]]} for it in spec.apply(items, ctx, f.get("params") or {})]
        else:
            items = spec.apply(items, ctx, f.get("params") or {})
    return items


def create_session(scope: dict, filters: list[dict], stack: bool) -> int:
    items = build_items(scope, filters, stack)
    row = q1(
        "INSERT INTO review_sessions(scope, case_id, filters, stack, items) VALUES (CAST(:s AS jsonb), :c, CAST(:f AS jsonb), :st, CAST(:i AS jsonb)) RETURNING id",
        s=jdump(scope), c=scope["id"] if scope["kind"] == "case" else None, f=jdump(filters), st=stack, i=jdump(items),
    )
    return row["id"]  # type: ignore[index]


@handler("review_prepare")
def run_review_prepare(ctx: JobContext) -> dict:
    scope = ctx.scope or {}
    filters = ctx.params["filters"]
    required = sorted({r for f in filters for r in FILTERS[f["key"]].requires})
    pl = features.plan(required, scope)
    features.run_prepare(ctx, pl, scope)
    step = ctx.add_step("Build review set", group="Review")
    ctx.start(step, total=1)
    sid = create_session(scope, filters, ctx.params.get("stack", True))
    ctx.finish(step)
    return {"session_id": sid, "message": "Review is ready"}


def session_items(sid: int, status: str = "all", archives: list[int] | None = None) -> dict:
    s = q1("SELECT * FROM review_sessions WHERE id = :i", i=sid)
    if s is None:
        raise KeyError(sid)
    items: list[Item] = s["items"]
    case_id = s["case_id"]
    shas = [m for it in items for m in it["members"]]
    copies = q(
        "SELECT af.sha256, af.archive_id, a.label, af.rel_path, af.device_path FROM archive_files af JOIN archives a ON a.id = af.archive_id "
        "WHERE af.sha256 = ANY(:s) ORDER BY af.id",
        s=shas,
    )
    by_sha: dict[str, list[dict]] = {}
    for c in copies:
        by_sha.setdefault(c["sha256"], []).append(c)
    verdicts = {}
    if case_id:
        verdicts = {r["sha256"]: r for r in q("SELECT * FROM verdicts WHERE case_id = :c AND sha256 = ANY(:s)", c=case_id, s=shas)}
    meta = {r["sha256"]: r for r in q("SELECT sha256, media_kind, ext FROM files WHERE sha256 = ANY(:s)", s=shas)}
    out = []
    counts = {"all": 0, "unreviewed": 0, "reviewed": 0}
    for it in items:
        cps = by_sha.get(it["sha"], [])
        if archives is not None and not any(c["archive_id"] in archives for c in cps):
            continue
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
        })
    arch = q(
        "SELECT a.id, a.label FROM archives a WHERE a.id IN (SELECT DISTINCT archive_id FROM archive_files WHERE sha256 = ANY(:s)) ORDER BY a.id",
        s=shas,
    )
    return {
        "session": {"id": s["id"], "scope": s["scope"], "case_id": case_id, "filters": s["filters"], "stack": s["stack"],
                    "label": describe(s["scope"]), "browse_only": case_id is None},
        "items": out, "counts": counts, "archives": arch,
    }


def set_verdict(case_id: int, sha: str, category: int | None, note: str | None, members: list[str] | None, reviewer: str | None) -> None:
    reviewer = reviewer or settings.get("reviewer_name") or None
    cur = q1("SELECT * FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=sha)
    if category is None and note is not None and cur:
        x("UPDATE verdicts SET note=:n, decided_at=now() WHERE case_id=:c AND sha256=:s", n=note, c=case_id, s=sha)
    else:
        x(
            "INSERT INTO verdicts(case_id, sha256, category, note, reviewer, propagated_from) VALUES (:c, :s, :cat, coalesce(:n, ''), :r, NULL) "
            "ON CONFLICT (case_id, sha256) DO UPDATE SET category = coalesce(EXCLUDED.category, verdicts.category), "
            "note = coalesce(:n, verdicts.note), reviewer = EXCLUDED.reviewer, decided_at = now(), propagated_from = NULL",
            c=case_id, s=sha, cat=category, n=note, r=reviewer,
        )
    v = q1("SELECT * FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=sha)
    x(
        "INSERT INTO verdict_history(case_id, sha256, category, note, reviewer) VALUES (:c, :s, :cat, :n, :r)",
        c=case_id, s=sha, cat=v["category"], n=v["note"], r=reviewer,  # type: ignore[index]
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

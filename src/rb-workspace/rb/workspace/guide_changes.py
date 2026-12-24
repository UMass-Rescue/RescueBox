"""What changed in a guided workflow after its later steps were done.

When a step is marked done, and when a search starts, the choices it rests on are saved with the guide (state "based" and
"basis"). Comparing those with the current choices tells which steps to go through again and which results are out of date.
Undoing a change therefore also undoes its effect. Nothing here deletes anything: categories, tags and notes belong to the
files, and old results stay until a search has been run again.

The order of the steps, and which step makes which choice, is the frontend's (guides_def.standing).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from rb.workspace.db import jdump, q, q1, x

# Choices that later steps build on. Categories, notes, and passages or details picked for the report only affect the report.
CHOICES = ("evidence", "known", "reported", "query", "tags", "looking_for")
# The searches of the workflows: the choices each one uses, and what a report calls it.
JOBS: dict[str, tuple[tuple[str, ...], str]] = {
    "signs_job": (("evidence",), "The search for warning signs"),
    "match_job": (("evidence", "reported"), "The search for the reported files"),
    "series_job": (("query", "evidence"), "The search for the closest matches"),
    "faces_job": (("evidence", "tags"), "The comparison of faces"),
    "clue_job": (("evidence",), "The search for clues"),
    "ai_job": (("evidence",), "The check for AI generation or editing"),
    "original_job": (("looking_for", "compare"), "The search for the original photo"),
    "person_job": (("looking_for", "compare"), "The search for photos of the same person"),
}
REPORT = "report_job"
TO_TEXT = ("transcribe_audio", "extract_text")

Phrase = tuple[str, str]  # said to the person using the workflow, and said in a report


def _fp(v: Any) -> str:
    return hashlib.sha1(json.dumps(v, default=str, sort_keys=True).encode()).hexdigest()[:16]


def _labels(ids: list[int] | None, case_id: int | None = None) -> dict[str, str]:
    """id → name of these archives, without those that were deleted or (with case_id) left the case."""
    return {str(r["id"]): r["label"] for r in q(
        "SELECT id, label FROM archives a WHERE id = ANY(:i) AND status <> 'deleting' AND (CAST(:c AS int) IS NULL OR EXISTS "
        "(SELECT 1 FROM case_archives ca WHERE ca.archive_id = a.id AND ca.case_id = :c)) ORDER BY id", i=ids or [], c=case_id)}


def _looking_for(g: dict, evidence: dict[str, str]) -> str | None:
    """The reported images that are searched for: the chosen ones, or else all but those with no signs of AI or editing."""
    if g["workflow"] != "altered":
        return None
    st = g["state"]
    images = {r["sha256"] for r in q("SELECT DISTINCT af.sha256 FROM archive_files af JOIN files f ON f.sha256 = af.sha256 "
                                     "WHERE af.archive_id = ANY(:a) AND f.media_kind = 'image'", a=[int(i) for i in evidence])}
    chosen = images & set(st.get("query_shas") or [])
    if not chosen:
        clear = {r["sha256"] for r in q("SELECT r.sha256 FROM job_results r JOIN jobs j ON j.id = r.job_id WHERE j.id = :j AND j.status = 'succeeded' "
                                        "AND r.payload->>'prediction' = 'likely real'", j=st.get("ai_job") or 0)}
        chosen = images - clear
    return _fp(sorted(chosen))


def _reported(g: dict) -> dict | None:
    st = g["state"]
    h = q1("SELECT md5(string_agg(hash, ',' ORDER BY hash)) AS h FROM hash_set_items WHERE set_id = :i", i=st.get("hash_set_id") or 0)
    # (without empty parts: a saved null would be dropped later, and look like a change)
    return {k: v for k, v in (("files", _labels(st.get("reported"), g["case_id"])), ("hashes", h and h["h"])) if v} or None


def now(g: dict) -> dict[str, Any]:
    """The choices as they are now."""
    st, marks = g["state"], g["state"].get("marks") or {}
    ev = _labels(st.get("evidence"), g["case_id"])
    return {"evidence": ev, "known": marks.get("known"), "reported": _reported(g), "query": (st.get("query") or {}).get("sha256"),
            "tags": marks.get("tags"), "looking_for": _looking_for(g, ev), "compare": _labels(st.get("compare"))}


def mark(g: dict, what: str) -> str:
    """Known lists belong to every case and tags to every workflow, so only what is done to them in the step itself counts as a
    change here. Returns what is saved for that."""
    if what == "known":
        return _fp([[r["name"], r["h"]] for r in q(
            "SELECT s.name, md5(string_agg(i.hash, ',' ORDER BY i.hash)) AS h FROM hash_sets s LEFT JOIN hash_set_items i ON i.set_id = s.id "
            "WHERE s.purpose = 'known' GROUP BY s.name ORDER BY s.name")])
    if what == "tags":
        return _fp(_tag_files(g))
    raise ValueError(f"unknown mark {what}")


def _first_marks(g: dict) -> None:
    """What the lists and tags are when the first step is done, so that only a real difference counts later."""
    marks = g["state"].get("marks") or {}
    if g["done"] and (new := {w: mark(g, w) for w in ("known", "tags") if w not in marks}):
        g["state"]["marks"] = {**marks, **new}
        _put(g["id"], marks=g["state"]["marks"])


def _tag_files(g: dict) -> list[str]:
    st = g["state"]
    ids = st.get("tags") or ([st["series"]["tag_id"]] if st.get("series") else [])
    return [f"{r['tag_id']}:{r['sha256']}" for r in q("SELECT tag_id, sha256 FROM file_tags WHERE tag_id = ANY(:t) ORDER BY 1, 2", t=ids)]


# ---------------------------------------------------------------------------
# In words
# ---------------------------------------------------------------------------
def _names(labels: list[str]) -> str:
    labels = [f"“{v}”" for v in labels]
    shown = labels if len(labels) < 4 else [*labels[:2], f"{len(labels) - 2} more"]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def _archives(was: dict | None, cur: dict | None, added: str = "", removed: str = "") -> list[Phrase]:
    was, cur = was or {}, cur or {}
    plus, minus = [v for k, v in cur.items() if k not in was], [v for k, v in was.items() if k not in cur]
    be = lambda v: "was" if len(v) == 1 else "were"  # noqa: E731
    return ([(f"you added {_names(plus)}{added}", f"{_names(plus)} {be(plus)} added{added}")] if plus else []) + (
        [(f"you removed {_names(minus)}{removed}", f"{_names(minus)} {be(minus)} removed{removed}")] if minus else [])


OTHER: dict[str, Phrase] = {
    "known": ("you changed the lists of known material", "the lists of known material changed"),
    "reported": ("you changed the reported files", "the reported files changed"),
    "query": ("you chose another picture", "another starting picture was chosen"),
    "tags": ("you changed which pictures are tagged", "the tagged pictures changed"),
    "looking_for": ("the images to search for changed", "the images to search for changed"),
}


def compare(was: dict, cur: dict, keys: tuple[str, ...]) -> list[tuple[str, Phrase]]:
    """(choice, phrase) for every choice that is no longer what it was."""
    out: list[tuple[str, Phrase]] = []
    for k in keys:
        if k in ("evidence", "compare"):
            where = ("", "") if k == "evidence" else (" to the places to look", " from the places to look")
            out += [(k, p) for p in _archives(was.get(k), cur.get(k), *where)]
        elif (was.get(k) or None) != (cur.get(k) or None):
            out.append((k, OTHER[k]))
    if any(k == "evidence" for k, _ in out):  # then the images to search for follow from it
        out = [o for o in out if o[0] != "looking_for"]
    return out


# ---------------------------------------------------------------------------
# Searches
# ---------------------------------------------------------------------------
def _inputs(key: str, cur: dict) -> dict:
    return {k: cur[k] for k in JOBS[key][0] if cur.get(k) is not None}


def _since(key: str, job: dict, was: dict, cur: dict) -> list[tuple[int, Phrase]]:
    """What wasn't ready yet when this search started: files still being processed, and text made later. (Jobs run one at a time.)"""
    if not job["started_at"]:
        return []
    out: list[tuple[int, Phrase]] = []
    used = {k: v for c in ("evidence", "compare") if c in JOBS[key][0] for k, v in (cur.get(c) or {}).items() if k in (was.get(c) or {})}
    for r in q("SELECT id, label FROM archives WHERE id = ANY(:i) AND ingested_at > :t ORDER BY id", i=[int(i) for i in used], t=job["started_at"]):
        out.append((r["id"], (f"“{r['label']}” finished processing",) * 2))
    if key == "signs_job":
        made = q("SELECT j.id FROM jobs j WHERE j.type = 'transform' AND j.status = 'succeeded' AND j.started_at > :t AND j.tool_key = ANY(:k) "
                 "AND coalesce((j.result_summary->>'made')::int, 0) > 0 AND EXISTS (SELECT 1 FROM archives a WHERE a.parent_archive_id = ANY(:e) "
                 "AND j.result_summary->'derived_ids' @> to_jsonb(a.id)) ORDER BY j.id",
                 t=job["started_at"], k=list(TO_TEXT), e=[int(i) for i in cur.get("evidence") or {}])
        if made:
            out.append((-made[-1]["id"], ("more recordings or documents were turned into text",) * 2))
    return out


def searches(g: dict, cur: dict) -> dict[str, dict]:
    """The searches whose results are out of date: key → {"why": [phrases], "sig": what they'd be based on now, "kept": bool}."""
    st = g["state"]
    out = {}
    for key in JOBS:
        job = q1("SELECT id, status, started_at FROM jobs WHERE id = :j", j=st[key]) if st.get(key) else None
        if not job or job["status"] in ("failed", "canceled", "interrupted"):
            continue
        was = (st.get("basis") or {}).get(key) or {}
        late = _since(key, job, was, cur)
        why = [p for _, p in compare(was, cur, JOBS[key][0])] + [p for _, p in late]
        if why:
            sig = _fp([_inputs(key, cur), [i for i, _ in late]])
            out[key] = {"why": why, "sig": sig, "kept": (st.get("kept") or {}).get(key) == sig}
    return out


def _report_basis(g: dict, cur: dict) -> str:
    """Everything a report is made from."""
    st = g["state"]
    verdicts = q1("SELECT md5(string_agg(v.sha256 || coalesce(v.category, 0)::text, ',' ORDER BY v.sha256)) AS h FROM verdicts v WHERE v.case_id = :c "
                  "AND EXISTS (SELECT 1 FROM archive_files af WHERE af.sha256 = v.sha256 AND af.archive_id = ANY(:a))",
                  c=g["case_id"], a=[int(i) for i in cur["evidence"]])
    new = q("SELECT ft.sha256 FROM file_tags ft JOIN tags t ON t.id = ft.tag_id WHERE t.name = 'New material' ORDER BY 1") if g["workflow"] in ("tip", "device") else []
    return _fp([{k: v for k, v in cur.items() if v and k != "compare"}, {k: st.get(k) for k in JOBS}, [st.get(k) or None for k in (
        "passages", "details", "findings", "authorized", "kept")], _tag_files(g), verdicts and verdicts["h"], [r["sha256"] for r in new]])


def left_out(g: dict) -> list[str]:
    """For the report: the searches that weren't run again after something they rest on changed."""
    return [f"{JOBS[k][1]} was last run before {_join([p[1] for p in v['why']])}, so it doesn't take that into account."
            for k, v in searches(g, now(g)).items()]


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


# ---------------------------------------------------------------------------
# Saving and showing
# ---------------------------------------------------------------------------
def _put(gid: int, **state: Any) -> None:
    x("UPDATE guides SET state = state || CAST(:s AS jsonb) WHERE id = :i", i=gid, s=jdump(state))


def record(g: dict, done: list[str], jobs: list[str], keep: list[str], mark_: str | None) -> None:
    """After an update: remember what the steps now marked done, and the searches just started, are based on."""
    st = g["state"]
    if mark_:
        st["marks"] = {**(st.get("marks") or {}), mark_: mark(g, mark_)}
        _put(g["id"], marks=st["marks"])
    jobs = [k for k in jobs if k in JOBS or k == REPORT]
    if not (done or jobs or keep):
        return
    _first_marks(g)
    cur = now(g)
    kept = {k: v for k, v in (st.get("kept") or {}).items() if k not in jobs}
    kept |= {k: v["sig"] for k, v in searches(g, cur).items() if k in keep}
    st["kept"] = kept
    basis = {**(st.get("basis") or {}), **{k: _inputs(k, cur) for k in jobs if k != REPORT}}
    if REPORT in jobs:
        basis[REPORT] = _report_basis(g, cur)
        done = [*done, *(s for s in ("result",) if s in g["done"])]  # a new report is all there is to do again in the last step
    based = {**(st.get("based") or {}), **{s: {k: cur[k] for k in CHOICES if cur[k]} for s in done}}
    _put(g["id"], kept=kept, basis=basis, based=based)


def _backfill(g: dict, cur: dict) -> None:
    """Workflows from before this was recorded: take the choices as they are now, and for a search where it really looked."""
    st = g["state"]
    new: dict[str, dict] = {}
    if (a := st.get("authorized")) and "archives" not in a:
        st["authorized"] = new["authorized"] = {**a, "archives": [int(i) for i in cur["evidence"]]}
    if steps := [s for s in g["done"] if s not in (st.get("based") or {})]:
        new["based"] = {**(st.get("based") or {}), **{s: {k: cur[k] for k in CHOICES if cur[k]} for s in steps}}
    basis = dict(st.get("basis") or {})
    for key in [k for k in JOBS if st.get(k) and k not in basis]:
        basis[key] = _inputs(key, cur)
        job = q1("SELECT scope FROM jobs WHERE id = :j", j=st[key])
        looked = ((job or {}).get("scope") or {}).get("archives")
        where = next((c for c in ("evidence", "compare") if c in JOBS[key][0]), None)
        if looked and where:
            basis[key][where] = _labels(looked)
    if st.get(REPORT) and REPORT not in basis:
        basis[REPORT] = _report_basis(g, cur)
    if basis != (st.get("basis") or {}):
        new["basis"] = basis
    if new:
        st.update(new)
        _put(g["id"], **new)


def view(g: dict) -> dict:
    """The guide, with what has changed: "drift" (step → [[choice, phrase]] since it was done), "outdated" (search → phrases,
    without those knowingly kept) and "report_old"."""
    _first_marks(g)
    cur = now(g)
    _backfill(g, cur)
    st = g["state"]
    based = st.get("based") or {}
    g["drift"] = {s: [[k, p[0]] for k, p in d] for s in g["done"] if (d := compare(based.get(s) or {}, cur, CHOICES))}
    g["outdated"] = {k: [p[0] for p in v["why"]] for k, v in searches(g, cur).items() if not v["kept"]}
    g["report_old"] = bool(st.get(REPORT)) and (st.get("basis") or {}).get(REPORT) != _report_basis(g, cur)
    return g

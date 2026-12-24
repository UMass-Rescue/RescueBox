"""Taking back the latest change in a guided workflow, as long as nothing was run again because of it.

Every change to a choice that later steps build on goes on a short list with the guide (state "undo", the latest last): what
was done, in words, and what the choice was before. Undoing always takes back the latest one only. The list is emptied when a
search or a report is started; the frontend, which knows the order of the steps, shortens it when a later step is gone through.
"""

from __future__ import annotations

import secrets
from pathlib import Path

from rb.workspace import deletion, hash_sets, jobs
from rb.workspace.db import jdump, q, q1, x
from rb.workspace.guide_changes import CHOICES, JOBS, REPORT, _fp, _names, compare, now
from rb.workspace.importer import _walk

WATCHED = (*CHOICES, "compare")
NOT_CHOICES = ("imports", "prev", "undo")  # saved along with a choice, but not part of it
LONGEST = 20


# ---------------------------------------------------------------------------
# Remembering a change
# ---------------------------------------------------------------------------
def remember(old: dict, new: dict, sent: dict, change: dict) -> None:
    """After an update: the guide before and after it, the state that was sent, and what the state doesn't show: change
    {"tagged": {"id", "files"}} or {"list": {"name", "purpose", "new", "old"}} (hash_sets.load and set_aside)."""
    had = new["state"].get("undo") or []
    undo = [] if any(sent.get(k) for k in (*JOBS, REPORT)) else _added(old, new, sent, change, had)
    if undo != had:
        x("UPDATE guides SET state = state || CAST(:s AS jsonb) WHERE id = :i", i=new["id"], s=jdump({"undo": undo[-LONGEST:]}))
    if undo != had or change.get("list") or "undo" in sent:
        hash_sets.drop_set_aside()


def _added(old: dict, new: dict, sent: dict, change: dict, undo: list[dict]) -> list[dict]:
    a, b = old["state"], new["state"]
    if not (old["done"] or any(a.get(k) for k in JOBS)):
        return undo  # nothing was built on the choices yet
    was, cur = now(old), now(new)
    changed = [k for k, _ in compare(was, cur, WATCHED) if k != "compare" or a.get("compare") is not None]  # (at first it's filled in by itself)
    ls = change.get("list") or {}
    if not changed:
        return _reloaded(undo, ls.get("old"), ls.get("new"))
    if undo and undo[-1]["before"] == _sig(cur):  # done and undone by hand
        return _reloaded(undo[:-1], (undo[-1].get("list") or {}).get("old"), ls.get("new"))
    keys = [k for k in sent if k not in NOT_CHOICES and a.get(k) != b.get(k)]
    marks, before = b.get("marks") or {}, a.get("marks") or {}
    imports = b.get("imports") or {}
    return [*undo, {
        "id": secrets.token_hex(4), "step": new["step"], "says": says(changed[0], a, b, was, cur, change), "before": _sig(was),
        "was": {k: a[k] for k in keys if k in a}, "unset": [k for k in keys if k not in a],
        "marks": {k: before[k] for k in marks if k in before and before[k] != marks[k]},
        "added": [int(k) for k in imports if k not in (a.get("imports") or {})],
        **{k: v for k, v in change.items() if v}}]


def _reloaded(undo: list[dict], was: int | None, now_: int | None) -> list[dict]:
    """The same list of hashes was loaded again: the change that first loaded it now stands for the new copy."""
    if not (was and now_):
        return undo
    return [{**u, "list": {**u["list"], "new": now_}} if (u.get("list") or {}).get("new") == was else u for u in undo]


def _sig(c: dict) -> str:
    return _fp({k: sorted(v) if k in ("evidence", "compare") else v for k, v in c.items() if v})


def says(choice: str, a: dict, b: dict, was: dict, cur: dict, change: dict) -> str:
    """The change, to go after "Undo". a, b: the guide's state before and after it; was, cur: the choices then and now."""
    def archives(x: dict | None, y: dict | None, to: str = "", of: str = "") -> str:
        x, y = x or {}, y or {}
        plus, minus = [v for k, v in y.items() if k not in x], [v for k, v in x.items() if k not in y]
        return " and ".join(([f"adding {_names(plus)}{to}"] if plus else []) + ([f"removing {_names(minus)}{of}"] if minus else []))

    if choice == "evidence":
        return archives(was["evidence"], cur["evidence"])
    if choice == "compare":
        return archives(was["compare"], cur["compare"], " to the places to look", " from the places to look")
    if choice == "reported":
        x, y = was["reported"] or {}, cur["reported"] or {}
        return archives(x.get("files"), y.get("files"), " to the reported files", " from the reported files") or (
            "adding the hashes" if not x.get("hashes") else "replacing the hashes")
    if choice == "query":
        return f"choosing “{(b.get('query') or {}).get('name') or 'another picture'}”"
    if choice == "looking_for":
        n = len(b.get("query_shas") or [])
        return f"choosing {n:,} image{'' if n == 1 else 's'} to search for" if n else "changing the images to search for"
    if choice == "known":
        ls = change.get("list") or {}
        return f"{'removing' if not ls.get('new') else 'updating' if ls.get('old') else 'loading'} the list “{ls['name']}”" if ls else "changing the lists"
    t = change.get("tagged") or {}
    name = (q1("SELECT name FROM tags WHERE id = :i", i=t.get("id") or 0) or {}).get("name")
    n = len(t.get("files") or [])
    return "changing the tags" if not name else f"tagging {n:,} picture{'' if n == 1 else 's'} “{name}”" if n else f"using the tag “{name}”"


def latest(g: dict) -> dict | None:
    undo = g["state"].get("undo") or []
    return {"id": undo[-1]["id"], "says": undo[-1]["says"], "earlier": len(undo) - 1} if undo else None


# ---------------------------------------------------------------------------
# Taking it back
# ---------------------------------------------------------------------------
def take_back(g: dict, uid: str) -> dict:
    """uid: the change that the button named, so that never another one is undone. Returns what was done, and the imports it stopped."""
    undo = g["state"].get("undo") or []
    if not undo or undo[-1]["id"] != uid:
        raise ValueError("Something else has changed since then, so this wasn't undone. Reload the page to see the latest change.")
    e = undo[-1]
    if ls := e.get("list"):
        hash_sets.put_back(ls["name"], ls["purpose"], ls.get("new"), ls.get("old"))
    if t := e.get("tagged"):
        x("DELETE FROM file_tags WHERE tag_id = :t AND sha256 = ANY(:s)", t=t["id"], s=t["files"])
    st = g["state"]
    imports, taken = dict(st.get("imports") or {}), dict(st.get("taken_out") or {})
    stopped = []
    for aid in e.get("added") or []:
        jid = imports.pop(str(aid), None)
        if _take_out(g, aid, jid):
            stopped.append(jid)
        else:
            taken[str(aid)] = jid
    x("UPDATE guides SET state = jsonb_strip_nulls((state - CAST(:u AS text[])) || CAST(:s AS jsonb)), updated_at = now() WHERE id = :i", i=g["id"],
      u=e["unset"], s=jdump({**e["was"], "undo": undo[:-1], "imports": imports, "taken_out": taken, "marks": {**(st.get("marks") or {}), **e["marks"]}}))
    hash_sets.drop_set_aside()
    return {"says": e["says"], "files": bool(e.get("added")), "stopped": stopped}


def _take_out(g: dict, aid: int, jid: int | None) -> bool:
    """Files that were added by the change leave the case again. What RescueBox worked out about them is kept, in case they're added
    again (put_back), unless it was still busy with them: then that stops, and True is returned."""
    a = q1("SELECT label, status FROM archives WHERE id = :a", a=aid)
    if a is None or q("SELECT 1 FROM guides WHERE case_id = :c AND id <> :g AND (state->'evidence' @> to_jsonb(CAST(:a AS int)) OR "
                      "state->'reported' @> to_jsonb(CAST(:a AS int)) OR state->'compare' @> to_jsonb(CAST(:a AS int)))", c=g["case_id"], g=g["id"], a=aid):
        return False  # another workflow on this case uses them too
    x("DELETE FROM case_archives WHERE case_id = :c AND archive_id = ANY(:a)", c=g["case_id"], a=deletion._tree(aid))
    seen = deletion.archive_preview(aid)
    if a["status"] == "ready" or seen["cases"] or seen["n_verdicts"] or seen["n_tags"]:
        return False
    if jid:
        jobs.cancel(jid)
    x("UPDATE archives SET status = 'deleting' WHERE id = :a", a=aid)
    jobs.submit("delete_archive", f"Delete data archive '{a['label']}'", {"archive_id": aid})
    return True


def put_back(g: dict, path: str) -> dict | None:
    """The files from this folder or extraction that were taken out before, back in the case. None if there are none, or they've changed since."""
    taken = g["state"].get("taken_out") or {}
    p = Path(path).expanduser()
    for a in q("SELECT id, label, kind, source_path, ingested_at FROM archives WHERE id = ANY(:i) AND status = 'ready' ORDER BY id DESC", i=[int(i) for i in taken]):
        if Path(a["source_path"]) == p and _unchanged(a, p):
            for i in deletion._tree(a["id"]):
                x("INSERT INTO case_archives(case_id, archive_id) VALUES (:c, :a) ON CONFLICT DO NOTHING", c=g["case_id"], a=i)
            return {"archive_id": a["id"], "job_id": taken[str(a["id"])], "label": a["label"]}
    return None


def _unchanged(a: dict, p: Path) -> bool:
    since = a["ingested_at"].timestamp()
    if a["kind"] != "folder":
        return p.is_file() and p.stat().st_mtime < since
    there = {f.relative_to(p).as_posix(): f.stat() for f in _walk(p)}
    had = {r["rel_path"]: r for r in q("SELECT rel_path, size, extract(epoch FROM mtime)::float AS at FROM archive_files WHERE archive_id = :a", a=a["id"])}
    return there.keys() == had.keys() and all(s.st_size == had[n]["size"] and abs(s.st_mtime - had[n]["at"]) < 1 for n, s in there.items())

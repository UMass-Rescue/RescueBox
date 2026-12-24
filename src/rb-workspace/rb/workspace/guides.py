"""Guided workflows: saved progress, and the facts about a case that their steps and reports show.

A guide is a preset path through the existing sections. It creates ordinary cases, archives, jobs, tags and verdicts, so
the same work continues in the workspace. Only its own progress lives here: the step, what is done, and the choices made.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image, ImageOps

from rb.workspace import guide_changes, guide_undo, hash_sets, texts
from rb.workspace.db import jdump, q, q1, x
from rb.workspace.guided_tools import SIGNS, evidence_text, line_at, read
from rb.workspace.scope import content_path, scope_archives

WORKFLOWS = ("tip", "device", "reported", "victim", "altered", "sextortion")


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------
_SELECT = "SELECT g.*, c.case_number, c.investigators FROM guides g JOIN cases c ON c.id = g.case_id"


def create(workflow: str, case_id: int, step: str) -> dict:
    if workflow not in WORKFLOWS:
        raise ValueError(f"unknown workflow {workflow}")
    row = q1("INSERT INTO guides(workflow, case_id, step) VALUES (:w, :c, :s) RETURNING id", w=workflow, c=case_id, s=step)
    return get(row["id"])  # type: ignore[index]


def get(gid: int) -> dict:
    g = q1(_SELECT + " WHERE g.id = :i", i=gid)
    if g is None:
        raise KeyError(f"workflow {gid}")
    return g


def listing(open_only: bool = True) -> list[dict]:
    return q(_SELECT + (" WHERE g.finished_at IS NULL" if open_only else "") + " ORDER BY g.updated_at DESC")


def update(gid: int, step: str | None = None, done: dict | None = None, state: dict | None = None, finished: bool | None = None,
           keep: list[str] | None = None, mark: str | None = None, change: dict | None = None) -> dict:
    """done / state: keys to merge into what is saved (a null value removes the key). keep: searches whose results the user keeps
    although they're out of date. mark: "known" or "tags", when the step that decides them has changed them (guide_changes).
    change: what undoing that would need to know (guide_undo)."""
    old = get(gid)
    x(
        "UPDATE guides SET step = coalesce(CAST(:s AS text), step), done = jsonb_strip_nulls(done || CAST(:d AS jsonb)), "
        "state = jsonb_strip_nulls(state || CAST(:st AS jsonb)), updated_at = now(), "
        "finished_at = CASE WHEN CAST(:f AS bool) IS NULL THEN finished_at WHEN :f THEN now() ELSE NULL END WHERE id = :i",
        i=gid, s=step, d=jdump(done or {}), st=jdump(state or {}), f=finished,
    )
    guide_changes.record(get(gid), [k for k, v in (done or {}).items() if v], [k for k, v in (state or {}).items() if v], keep or [], mark)
    guide_undo.remember(old, get(gid), state or {}, change or {})
    return get(gid)


def relabel(archive_ids: list[int], old: str, new: str) -> None:
    """A guide adds "(case number)" to a label that's taken; keep it right when the case changes."""
    x("UPDATE archives a SET label = replace(a.label, :o, :n) WHERE a.id = ANY(:i) AND strpos(a.label, :o) > 0 "
      "AND NOT EXISTS (SELECT 1 FROM archives b WHERE b.label = replace(a.label, :o, :n))", i=archive_ids, o=f"({old})", n=f"({new})")


def change_case(gid: int, case_id: int, step: str, move_files: bool = False) -> dict:
    """Work on another case instead. Everything chosen or found so far belongs to the old case, so the guide starts over.
    move_files: take the archives that were added in this guide along to the new case."""
    g = get(gid)
    old = g["case_id"]
    target = q1("SELECT case_number FROM cases WHERE id = :c", c=case_id)
    if target is None:
        raise KeyError(f"case {case_id}")
    if case_id == old:
        return g
    if move_files:
        imports = g["state"].get("imports") or {}
        # with the transcripts and other archives made from them
        ids = [r["id"] for r in q(
            "SELECT a.id FROM archives a JOIN case_archives ca ON ca.archive_id = a.id WHERE ca.case_id = :c AND a.status <> 'deleting' "
            "AND (a.id = ANY(:i) OR a.parent_archive_id = ANY(:i))", c=old, i=[int(i) for i in imports])]
        for i in ids:
            x("INSERT INTO case_archives(case_id, archive_id) VALUES (:c, :a) ON CONFLICT DO NOTHING", c=case_id, a=i)
        x("DELETE FROM case_archives WHERE case_id = :c AND archive_id = ANY(:i)", c=old, i=ids)
        relabel(ids, g["case_number"], target["case_number"])
        x("UPDATE jobs SET case_id = :c WHERE id = ANY(:j) AND type = 'import'", c=case_id, j=[int(j) for j in imports.values()])
    have = originals(case_id)
    state = {"evidence": have, "owner": g["state"].get("owner"),
             "imports": {k: v for k, v in (g["state"].get("imports") or {}).items() if int(k) in have}}
    x("UPDATE guides SET case_id = :c, step = :s, done = '{}', state = jsonb_strip_nulls(CAST(:st AS jsonb)), finished_at = NULL, updated_at = now() WHERE id = :i",
      c=case_id, s=step, st=jdump(state), i=gid)
    return get(gid)


def delete(gid: int) -> None:
    x("DELETE FROM guides WHERE id = :i", i=gid)
    hash_sets.drop_set_aside()


# ---------------------------------------------------------------------------
# Facts about a case's evidence
# ---------------------------------------------------------------------------
def originals(case_id: int, archives: list[int] | None = None) -> list[int]:
    """The case's original (not generated) archives, optionally only some of them."""
    ids = [r["id"] for r in q(
        "SELECT a.id FROM archives a JOIN case_archives ca ON ca.archive_id = a.id WHERE ca.case_id = :c AND a.kind <> 'derived' "
        "AND a.status <> 'deleting' ORDER BY a.id", c=case_id)]
    return ids if archives is None else [i for i in ids if i in archives]


def evidence(case_id: int, archives: list[int] | None = None) -> dict[str, str]:
    """sha256 → media kind of every distinct original file."""
    return {r["sha256"]: r["media_kind"] for r in q(
        "SELECT DISTINCT f.sha256, f.media_kind FROM archive_files af JOIN files f ON f.sha256 = af.sha256 WHERE af.archive_id = ANY(:a)",
        a=originals(case_id, archives))}


READABLE = ("Text", "Document text", "Transcript")  # not RescueBox's own descriptions and summaries


def facts(case_id: int, archives: list[int] | None = None) -> dict:
    ev = evidence(case_id, archives)
    known = hash_sets.known(list(ev))
    verdicts = {r["sha256"]: r["category"] for r in q(
        "SELECT sha256, category FROM verdicts WHERE case_id = :c AND category IS NOT NULL AND sha256 = ANY(:s)", c=case_id, s=list(ev))}
    by_kind: dict[str, int] = {}
    for k in ev.values():
        by_kind[k] = by_kind.get(k, 0) + 1
    by_set: dict[str, int] = {}
    for names in known.values():
        for n in names:
            by_set[n] = by_set.get(n, 0) + 1
    # what can be read and searched: chats and other text files, and the recordings and documents already turned into text
    wordy = [s for s, k in ev.items() if k in ("text", "audio", "video", "document")]
    # (a transcript made in another case isn't searched in this one)
    here = {a["id"] for a in scope_archives({"kind": "case", "id": case_id, "archives": archives})}
    found = {s: any(t["via"] in READABLE and (t["archive_id"] is None or t["archive_id"] in here) for t in ts)
             for s, ts in texts.texts_for(wordy).items()}
    no_text: dict[str, int] = {}
    for s in wordy:
        if not found.get(s) and ev[s] != "text":
            kind = "document" if ev[s] == "document" else "recording"
            no_text[kind] = no_text.get(kind, 0) + 1
    copies = q1("SELECT count(*) AS n FROM archive_files WHERE archive_id = ANY(:a)", a=originals(case_id, archives))["n"]  # type: ignore[index]
    return {
        "n_files": len(ev), "n_copies": copies, "by_kind": by_kind,
        "n_text": sum(found.values()), "no_text": no_text,
        "n_known": len(known), "known_by_set": by_set, "n_known_sets": len(hash_sets.listing("known")),
        "categories": {str(k): sum(1 for v in verdicts.values() if v == k) for k in (1, 2, 3)},
        "n_reviewed": len(verdicts),
        "n_unreviewed": sum(1 for s in ev if s not in verdicts and s not in known),
        "n_unreviewed_visual": sum(1 for s, k in ev.items() if k in ("image", "video") and s not in verdicts and s not in known),
    }


def photo_metadata(sha: str) -> dict[str, Any]:
    """Camera, date taken and location stored in the photo itself (empty when it has none, as in most screenshots
    and most images sent through an app)."""
    p = content_path(sha)
    if not p:
        return {}
    try:
        with Image.open(p) as im:
            ex = im.getexif()
            if not ex:
                return {}
            sub, gps = ex.get_ifd(ExifTags.IFD.Exif), ex.get_ifd(ExifTags.IFD.GPSInfo)
    except Exception:  # noqa: BLE001  unreadable or not an image
        return {}
    out: dict[str, Any] = {}

    def clean(v: Any) -> str:
        return str(v).replace("\x00", "").strip()

    make, model = clean(ex.get(271, "")), clean(ex.get(272, ""))
    camera = model if model.lower().startswith(make.lower()) else f"{make} {model}".strip()
    if camera:
        out["camera"] = camera
    taken = clean(sub.get(36867) or sub.get(36868) or "")
    if re.match(r"\d{4}:\d\d:\d\d", taken):
        out["taken"] = taken[:10].replace(":", "-") + taken[10:]
    try:
        def deg(v, ref):
            d = float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
            return round(-d if ref in ("S", "W") else d, 6)

        if 2 in gps and 4 in gps:
            out["lat"], out["lon"] = deg(gps[2], gps.get(1)), deg(gps[4], gps.get(3))
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        pass
    return out


def files(case_id: int, categories: list[int] | None = None, known: bool | None = None, tag_id: int | None = None,
          archives: list[int] | None = None, shas: list[str] | None = None, kinds: list[str] | None = None) -> list[dict]:
    """Original files with everything a step or report says about them: verdict, where each copy was, dates, tags."""
    ev = evidence(case_id, archives)
    pick = [s for s in ev if (shas is None or s in set(shas)) and (kinds is None or ev[s] in kinds)]
    kn = hash_sets.known(pick)
    verdicts = {r["sha256"]: r for r in q("SELECT * FROM verdicts WHERE case_id = :c AND sha256 = ANY(:s)", c=case_id, s=pick)}
    tags: dict[str, list[dict]] = {}
    for r in q("SELECT ft.sha256, t.id, t.name FROM file_tags ft JOIN tags t ON t.id = ft.tag_id WHERE ft.sha256 = ANY(:s) ORDER BY t.name", s=pick):
        tags.setdefault(r["sha256"], []).append({"id": r["id"], "name": r["name"]})
    if categories is not None:
        pick = [s for s in pick if (verdicts.get(s) or {}).get("category") in categories]
    if known is not None:
        pick = [s for s in pick if (s in kn) == known]
    if tag_id is not None:
        pick = [s for s in pick if any(t["id"] == tag_id for t in tags.get(s, []))]
    copies: dict[str, list[dict]] = {}
    for r in q(
        "SELECT af.sha256, af.archive_id, a.label, a.kind, a.device_name, af.rel_path, af.device_path, af.mtime, af.deleted_state "
        "FROM archive_files af JOIN archives a ON a.id = af.archive_id WHERE af.sha256 = ANY(:s) AND af.archive_id = ANY(:a) ORDER BY af.id",
        s=pick, a=originals(case_id, archives),
    ):
        copies.setdefault(r.pop("sha256"), []).append(r)
    meta = {r["sha256"]: r for r in q("SELECT sha256, sha1, md5, size, ext, media_kind FROM files WHERE sha256 = ANY(:s)", s=pick)}
    out = []
    for s in pick:
        cps = copies.get(s, [])
        v = verdicts.get(s)
        out.append({
            **meta[s], "name": (cps[0]["rel_path"] if cps else s).split("/")[-1], "copies": cps, "known": kn.get(s, []), "tags": tags.get(s, []),
            "verdict": {k: v[k] for k in ("category", "note", "reviewer", "decided_at")} if v else None,
        })
    out.sort(key=lambda r: (r["copies"][0]["archive_id"] if r["copies"] else 0, r["copies"][0]["rel_path"] if r["copies"] else ""))
    return out


# ---------------------------------------------------------------------------
# Finding the pictures closest to one picture
# ---------------------------------------------------------------------------
def used_tags(state: dict) -> list[int]:
    """The tags this workflow's files were given. Earlier workflows saved one series instead."""
    return state.get("tags") or ([state["series"]["tag_id"]] if state.get("series") else [])


def query_image(path: str) -> dict:
    """A picture chosen from the computer to search with. It isn't added to RescueBox: the guide keeps its hashes and a small preview."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError("RescueBox can't find that file.")
    try:
        with Image.open(p) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((320, 320))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80)
    except Exception as e:  # noqa: BLE001  not an image, or damaged
        raise ValueError("RescueBox can't open this file as a picture. Choose a photo, such as a .jpg or .png file.") from e
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    return {"path": str(p), "name": p.name, "sha256": sha, "md5": hashlib.md5(data).hexdigest(), "sha1": hashlib.sha1(data).hexdigest(),
            "in_rescuebox": q1("SELECT 1 AS y FROM files WHERE sha256 = :s", s=sha) is not None,
            "preview": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}


def closest_matches(job_id: int, case_id: int) -> list[dict]:
    """What closest_matches returned, closest first: each picture with the cases it's in and its tags."""
    rows = q("SELECT r.*, f.media_kind FROM job_results r JOIN files f ON f.sha256 = r.sha256 WHERE r.job_id = :j ORDER BY r.rank", j=job_id)
    shas = [r["sha256"] for r in rows]
    where: dict[str, list[dict]] = {}
    for r in q(
        "SELECT af.sha256, af.rel_path, a.label, c.id, c.case_number FROM archive_files af JOIN archives a ON a.id = af.archive_id "
        "LEFT JOIN case_archives ca ON ca.archive_id = a.id LEFT JOIN cases c ON c.id = ca.case_id "
        "WHERE af.sha256 = ANY(:s) AND a.status <> 'deleting' ORDER BY (c.id = :c) DESC NULLS LAST, af.id", s=shas, c=case_id):
        where.setdefault(r["sha256"], []).append(r)
    tags: dict[str, list[str]] = {}
    for r in q("SELECT ft.sha256, t.name FROM file_tags ft JOIN tags t ON t.id = ft.tag_id WHERE ft.sha256 = ANY(:s) ORDER BY t.name", s=shas):
        tags.setdefault(r["sha256"], []).append(r["name"])
    out = []
    for r in rows:
        places = where.get(r["sha256"])
        if not places or not r["signals"]:
            continue
        cases = list(dict.fromkeys("This case" if w["id"] == case_id else f"Case {w['case_number']}" if w["id"] else f"Not in a case: {w['label']}" for w in places))
        out.append({"sha256": r["sha256"], "media_kind": r["media_kind"], "name": places[0]["rel_path"].split("/")[-1], "signals": r["signals"], "cases": cases,
                    "tags": tags.get(r["sha256"], [])})
    return out


# ---------------------------------------------------------------------------
# Offender's details: accounts, numbers, payments and threats, with dates
# ---------------------------------------------------------------------------
DETAILS: list[tuple[str, str, str]] = [  # (kind, label, pattern); earlier kinds win when two overlap
    ("email", "Email address", r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    ("link", "Link", r"https?://[^\s<>\"')\]]+"),
    ("phone", "Phone number", r"(?<![\w.])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?!\w)|(?<!\w)\+\d{10,14}(?!\w)"),
    ("payment", "Payment detail", r"(?<!\w)\$[A-Za-z]\w{2,19}\b|\b(?:bc1[a-z0-9]{25,60}|[13][1-9A-HJ-NP-Za-km-z]{25,34})\b"),
    ("account", "Account name", r"(?<![\w@/])@[A-Za-z0-9_.]{3,30}\b|\b(?:snap(?:chat)?|insta(?:gram)?|discord|telegram|kik|whatsapp)(?: is| me|:| @| -)+ ?[\w.#]{3,30}"),
    ("payment", "Request for payment", SIGNS["payment"][1]),
    ("threat", "Threat", SIGNS["threat"][1]),
]
_DATE = re.compile(
    r"\b\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?)?|\b\d{1,2}/\d{1,2}/\d{2,4}(?:,? \d{1,2}:\d\d(?::\d\d)?(?: ?[AP]M)?)?", re.I)


def find_details(text: str) -> list[dict]:
    """Every detail in one text: {kind, label, value, context, date}. date is the last one written on or above its line."""
    dates = [(m.start(), m.group(0)) for m in _DATE.finditer(text)]
    taken: list[tuple[int, int]] = []
    out = []
    for kind, label, pattern in DETAILS:
        for m in re.finditer(pattern, text, re.I):
            if any(a < m.end() and m.start() < b for a, b in taken):
                continue
            ctx = line_at(text, m.start(), m.end())
            if label in ("Threat", "Request for payment") and any(o["label"] == label and o["context"] == ctx for o in out):
                continue  # one message, even when several of its words match
            taken.append(m.span())
            eol = text.find("\n", m.end())
            before = [d for pos, d in dates if pos < (len(text) if eol < 0 else eol)]
            out.append({"pos": m.start(), "kind": kind, "label": label, "value": m.group(0).strip(),
                        "context": ctx, "date": before[-1] if before else None})
    out.sort(key=lambda r: r["pos"])
    return out


def details(case_id: int, archives: list[int] | None = None) -> list[dict]:
    scope: dict = {"kind": "case", "id": case_id}
    if archives:
        scope["archives"] = archives
    shas = [f["sha256"] for f in evidence_text(scope)]
    roots = texts.roots(shas)
    where = {r["sha256"]: r for r in q(
        "SELECT DISTINCT ON (af.sha256) af.sha256, a.label, af.rel_path, af.mtime FROM archive_files af JOIN archives a ON a.id = af.archive_id "
        "WHERE af.sha256 = ANY(:s) AND a.id = ANY(:a) ORDER BY af.sha256, af.id",
        s=list({e for v in roots.values() for e in v}), a=originals(case_id, archives))}
    out = []
    for s in shas:
        src = (roots.get(s) or [s])[0]
        w = where.get(src, {})
        for d in find_details(read(s)):
            key = hashlib.sha1(f"{s}:{d.pop('pos')}:{d['value']}".encode()).hexdigest()[:16]
            out.append({**d, "id": key, "sha256": src, "file": (w.get("rel_path") or "").split("/")[-1], "archive": w.get("label"),
                        "file_date": w["mtime"].isoformat() if w.get("mtime") else None, "transcript": src != s})
    return out

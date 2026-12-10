"""Evidence ↔ text. In Review, every item is a piece of original evidence; text generated from it counts toward it.

Transforms write text files (transcripts, image descriptions, extracted document text, summaries) into derived
archives and record ``file_lineage`` (derived → source). Review folds every generated file into the original
evidence it was made from, and text mode reads that evidence through its texts: its own text (a text file), then
generated ones.
"""

from __future__ import annotations

import re
from pathlib import Path

from rb.workspace.db import q
from rb.workspace.scope import content_path

VIA = {
    "transcribe_audio": "Transcript",
    "describe_images": "Description",
    "extract_text": "Document text",
    "summarize_docs": "Summary",
}
OWN_TEXT = "Text"  # a text file read as itself
VIA_ORDER = [OWN_TEXT, "Document text", "Transcript", "Description", "Summary"]
NO_TEXT = "No text yet"  # pseudo source for items without any text (text mode, when included)

# Which Transform gives evidence of each kind a text (hints for items that have none yet).
TEXT_TRANSFORM = {
    "audio": ("transcribe_audio", "Transcribe Audio"),
    "video": ("transcribe_audio", "Transcribe Audio"),
    "image": ("describe_images", "Describe Images"),
    "document": ("extract_text", "Extract Document Text"),
}
MONO_EXT = {".csv", ".json", ".xml", ".log", ".html", ".htm"}
MAX_DEPTH = 4  # e.g. document → extracted text → summary
_TIMESTAMP = re.compile(r"^\[\s*\d+(?:\.\d+)?s\]\s?", re.M)


def model_tag(model: str | None) -> str:
    return (model or "").split("/")[-1].replace(":latest", "")


def _original(shas: list[str]) -> set[str]:
    """Shas with at least one copy in an original (non-derived) archive: evidence in their own right."""
    if not shas:
        return set()
    rows = q(
        "SELECT DISTINCT af.sha256 FROM archive_files af JOIN archives a ON a.id = af.archive_id "
        "WHERE af.sha256 = ANY(:s) AND a.kind <> 'derived' AND a.status <> 'deleting'",
        s=list(shas),
    )
    return {r["sha256"] for r in rows}


def roots(shas: list[str]) -> dict[str, list[str]]:
    """The original evidence each file stands for: itself, or for generated text the file(s) it was made from.

    Identical generated texts (e.g. two silent recordings with the same empty transcript) stand for every source.
    """
    shas = list(dict.fromkeys(shas))
    original = _original(shas)
    parents: dict[str, list[str]] = {}
    frontier = [s for s in shas if s not in original]
    seen = set(frontier)
    for _ in range(MAX_DEPTH):
        if not frontier:
            break
        rows = q(
            "SELECT DISTINCT l.derived_sha256 AS d, l.source_sha256 AS s FROM file_lineage l "
            "JOIN archives a ON a.id = l.derived_archive_id "
            "WHERE l.derived_sha256 = ANY(:f) AND a.status <> 'deleting' ORDER BY l.source_sha256",
            f=frontier,
        )
        nxt = []
        for r in rows:
            parents.setdefault(r["d"], []).append(r["s"])
            if r["s"] not in seen:
                seen.add(r["s"])
                nxt.append(r["s"])
        original |= _original(nxt)
        frontier = [s for s in nxt if s not in original]

    def resolve(s: str, depth: int = 0) -> list[str]:
        if s in original or s not in parents or depth >= MAX_DEPTH:
            return [s]
        out: list[str] = []
        for p in parents[s]:
            out += resolve(p, depth + 1)
        return out

    return {s: list(dict.fromkeys(resolve(s))) for s in shas}


def texts_for(evidence: list[str]) -> dict[str, list[dict]]:
    """The texts to read each piece of evidence through, best first.

    Each text: {sha, via, label, model, archive_id, archive, ext}. ``label`` tells texts of the same kind
    apart (e.g. descriptions by two models, or a re-run kept as a new archive).
    """
    ev = list(dict.fromkeys(evidence))
    out: dict[str, list[dict]] = {e: [] for e in ev}
    if not ev:
        return out
    for r in q("SELECT sha256, ext FROM files WHERE sha256 = ANY(:s) AND media_kind = 'text'", s=ev):
        out[r["sha256"]].append({"sha": r["sha256"], "via": OWN_TEXT, "model": None, "archive_id": None, "archive": None, "ext": r["ext"]})
    owners: dict[str, set[str]] = {e: {e} for e in ev}
    via_of: dict[str, str] = {}  # generated text → what it is (to name texts made from texts: "Summary of transcript")
    frontier, seen = list(ev), set(ev)
    for _ in range(MAX_DEPTH):
        if not frontier:
            break
        rows = q(
            "SELECT l.source_sha256 AS s, l.derived_sha256 AS d, l.transform_key AS k, l.model, a.id AS aid, a.label, f.ext "
            "FROM file_lineage l JOIN archives a ON a.id = l.derived_archive_id JOIN files f ON f.sha256 = l.derived_sha256 "
            "WHERE l.source_sha256 = ANY(:f) AND a.status <> 'deleting' AND f.media_kind = 'text' ORDER BY a.id DESC",
            f=frontier,
        )
        nxt = []
        for r in rows:
            via = VIA.get(r["k"], r["k"])
            for owner in owners.get(r["s"], ()):
                of = via_of.get(r["s"]) if r["s"] != owner else None
                out[owner].append({"sha": r["d"], "via": via, "of": of, "model": r["model"], "archive_id": r["aid"],
                                   "archive": r["label"], "ext": r["ext"]})
                owners.setdefault(r["d"], set()).add(owner)
            via_of.setdefault(r["d"], via)
            if r["d"] not in seen:
                seen.add(r["d"])
                nxt.append(r["d"])
        frontier = nxt
    for e, lst in out.items():
        uniq, have = [], set()
        for t in lst:  # newest derived archive first within each kind of text
            if t["sha"] not in have:
                have.add(t["sha"])
                uniq.append(t)
        uniq.sort(key=lambda t: (VIA_ORDER.index(t["via"]) if t["via"] in VIA_ORDER else len(VIA_ORDER), t.get("of") is not None))
        _label(uniq)
        out[e] = uniq
    return out


def _label(texts: list[dict]) -> None:
    by_name: dict[str, list[dict]] = {}
    for t in texts:
        t["label"] = t["via"] + (f" of {t['of'].lower()}" if t.get("of") else "")
        by_name.setdefault(t["label"], []).append(t)
    for ts in by_name.values():
        if len(ts) < 2:
            continue
        for t in ts:  # e.g. descriptions by two models
            if t["model"]:
                t["label"] += f" ({model_tag(t['model'])})"
        labels = [t["label"] for t in ts]
        for t in ts:
            if labels.count(t["label"]) > 1:  # same kind and model: a re-run kept as a new archive ("… #2")
                m = re.search(r" (#\d+)$", t["archive"] or "")
                if m:
                    t["label"] += f" {m.group(1)}"


def read_text(sha: str, limit: int | None = None) -> tuple[str, int]:
    """(text, total characters) of a text file; at most ``limit`` characters are returned."""
    p = content_path(sha)
    if not p:
        return "", 0
    try:
        if limit is None:
            txt = Path(p).read_text(encoding="utf-8", errors="ignore")
            return txt, len(txt)
        size = Path(p).stat().st_size
        with open(p, "rb") as fh:
            data = fh.read(limit * 4)
        txt = data.decode("utf-8", errors="ignore")
        total = len(txt) if len(data) >= size else max(size, len(txt))  # characters ≈ bytes beyond what was read
        return txt[:limit], total
    except OSError:
        return "", 0


_LANGUAGE_HEADER = re.compile(r"\ALanguage: [\w-]+[^\n]*\n")  # first line of a Whisper transcript


def plain(text: str) -> str:
    """Text without the transcript header and timestamps, whitespace collapsed."""
    return " ".join(_TIMESTAMP.sub("", _LANGUAGE_HEADER.sub("", text)).split())


def snippet(text: str, n: int = 240) -> str:
    s = plain(text[: n * 20])
    return s[:n] + ("…" if len(s) > n else "")


def normalized(text: str) -> str:
    return plain(text).lower()


def is_empty(text: str, min_chars: int = 20) -> bool:
    return len(plain(text)) < min_chars


def timestamps(text: str) -> list[tuple[int, int, float]]:
    """(start, end, seconds) of each transcript line's "[   41.0s]" prefix."""
    out = []
    for m in re.finditer(r"^\[\s*(\d+(?:\.\d+)?)s\]", text, re.M):
        out.append((m.start(), m.end(), float(m.group(1))))
    return out


def locate(text: str, passage: str) -> tuple[int, int] | None:
    """Where a passage sits in the full text, tolerating whitespace changes.

    Search Text matches chunks of whitespace-collapsed text that may start mid-word, so match on the words.
    """
    words = passage.strip().rstrip("…").split()[:80]
    if len(words) < 3:
        return None
    m = re.search(r"\s+".join(re.escape(w) for w in words), text)
    if m:
        return m.start(), m.end()
    m = re.search(r"\s+".join(re.escape(w) for w in words[:12]), text)  # the passage was cut mid-word at its end
    return (m.start(), m.end()) if m else None

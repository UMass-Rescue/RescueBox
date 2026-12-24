"""Lists of file hashes: known (already categorized) material, and files reported in a tip when only hashes are available.

Matching is an exact comparison of SHA-256, SHA-1 or MD5 against the hashes computed at import: no model, no plugin.
Known files are only hidden from Review (the "hide_known" filter); they stay in their archive and are still counted.
"""

from __future__ import annotations

import re
from pathlib import Path

from rb.workspace.db import q, q1, x, xmany

PURPOSES = ("known", "reported")
# MD5 (32), SHA-1 (40) or SHA-256 (64) written in hex, anywhere in a text, CSV or JSON file.
_HASH = re.compile(r"(?<![0-9A-Za-z])(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{40}|[0-9a-fA-F]{32})(?![0-9A-Za-z])")
_MATCH = "(h.hash = f.sha256 OR h.hash = f.sha1 OR h.hash = f.md5)"


def parse(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).lower() for m in _HASH.finditer(text)))


def load(name: str, purpose: str, path: str | None = None, text: str | None = None, case_id: int | None = None, keep_old: bool = False) -> dict:
    """Create a hash set, or replace the hashes of the set with the same name (that is how a set is updated).
    keep_old: set the replaced one aside instead, so a guided workflow can undo this. Its id is returned as "old"."""
    if purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {', '.join(PURPOSES)}")
    if path:
        p = Path(path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {p}")
        text = p.read_text(encoding="utf-8", errors="ignore")
        name = name.strip() or p.stem
    name = name.strip()
    if not name:
        raise ValueError("Give the list a name")
    hashes = parse(text or "")
    if not hashes:
        raise ValueError("No MD5, SHA-1 or SHA-256 hashes were found in it")
    old = q1("SELECT id, purpose FROM hash_sets WHERE name = :n", n=name)
    if old and old["purpose"] != purpose:
        raise ValueError(f"A list named '{name}' already exists for another use")
    if old and keep_old:
        set_aside(old["id"])
    if old and not keep_old:
        sid = old["id"]
        x("DELETE FROM hash_set_items WHERE set_id = :i", i=sid)
        x("UPDATE hash_sets SET updated_at = now(), case_id = :c WHERE id = :i", i=sid, c=case_id)
    else:
        sid = q1("INSERT INTO hash_sets(name, purpose, case_id) VALUES (:n, :p, :c) RETURNING id", n=name, p=purpose, c=case_id)["id"]  # type: ignore[index]
    xmany("INSERT INTO hash_set_items(set_id, hash) VALUES (:i, :h)", [{"i": sid, "h": h} for h in hashes])
    return {"id": sid, "name": name, "purpose": purpose, "n_hashes": len(hashes), "updated": bool(old), "old": old["id"] if old and keep_old else None}


def listing(purpose: str | None = None) -> list[dict]:
    return q(
        "SELECT s.*, (SELECT count(*) FROM hash_set_items i WHERE i.set_id = s.id) AS n_hashes FROM hash_sets s "
        "WHERE s.purpose = ANY(:p) ORDER BY s.name",
        p=[purpose] if purpose else list(PURPOSES),
    )


def delete(sid: int) -> None:
    x("DELETE FROM hash_sets WHERE id = :i", i=sid)


def set_aside(sid: int) -> None:
    """Out of use and out of every list, but it can still be put back."""
    x("UPDATE hash_sets SET purpose = 'set_aside', name = name || ' (set aside ' || id || ')' WHERE id = :i", i=sid)


def put_back(name: str, purpose: str, new: int | None, old: int | None) -> None:
    """Undo a load (new, and old if it replaced one) or a removal (old)."""
    if q1("SELECT 1 FROM hash_sets WHERE name = :n AND id <> :i", n=name, i=new or 0) or (old and not q1("SELECT 1 FROM hash_sets WHERE id = :i", i=old)):
        raise ValueError(f"The list “{name}” has been changed again since then, so this can't be undone.")
    if new:
        delete(new)
    if old:
        x("UPDATE hash_sets SET purpose = :p, name = :n WHERE id = :i", i=old, p=purpose, n=name)


def drop_set_aside() -> None:
    """Delete the ones that no workflow can put back anymore."""
    x("DELETE FROM hash_sets s WHERE s.purpose = 'set_aside' AND NOT EXISTS (SELECT 1 FROM guides g, jsonb_array_elements(coalesce(g.state->'undo', '[]')) u "
      "WHERE (u->'list'->>'old')::int = s.id)")


def known(shas: list[str]) -> dict[str, list[str]]:
    """sha256 → names of the known-material sets it matches (only files that match)."""
    if not shas:
        return {}
    out: dict[str, list[str]] = {}
    for r in q(
        f"SELECT DISTINCT f.sha256, s.name FROM files f JOIN hash_set_items h ON {_MATCH} JOIN hash_sets s ON s.id = h.set_id "
        "WHERE s.purpose = 'known' AND f.sha256 = ANY(:s) ORDER BY s.name",
        s=list(shas),
    ):
        out.setdefault(r["sha256"], []).append(r["name"])
    return out


def in_set(set_id: int, shas: list[str]) -> dict[str, str]:
    """sha256 → the listed hash it matches, for one set."""
    rows = q(f"SELECT f.sha256, h.hash FROM files f JOIN hash_set_items h ON {_MATCH} WHERE h.set_id = :i AND f.sha256 = ANY(:s)",
             i=set_id, s=list(shas))
    return {r["sha256"]: r["hash"] for r in rows}

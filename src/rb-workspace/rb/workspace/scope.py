"""Scope = case | archive | tag (a case can be narrowed by tag and/or archives) → file set."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rb.workspace.config import CACHE_DIR, DERIVED_DIR, work_path
from rb.workspace.db import q, q1


def scope_archives(scope: dict) -> list[dict]:
    kind = scope["kind"]
    if kind == "case":
        rows = q(
            "SELECT a.* FROM archives a JOIN case_archives ca ON ca.archive_id = a.id "
            "WHERE ca.case_id = :c AND a.status <> 'deleting' "
            "ORDER BY coalesce(a.parent_archive_id, a.id), a.parent_archive_id NULLS FIRST, a.id",
            c=scope["id"],
        )
        narrow = scope.get("archives")
        if narrow:
            rows = [r for r in rows if r["id"] in narrow or r["parent_archive_id"] in narrow]
        return rows
    if kind == "archive":
        return q("SELECT * FROM archives WHERE id = :a", a=scope["id"])
    if kind == "tag":
        return q(
            "SELECT DISTINCT a.* FROM archives a JOIN archive_files af ON af.archive_id = a.id "
            "JOIN file_tags ft ON ft.sha256 = af.sha256 WHERE ft.tag_id = :t ORDER BY a.id",
            t=scope["id"],
        )
    if kind == "all":  # every archive on this computer, optionally without those of one case, or only the ones named
        rows = q(
            "SELECT * FROM archives WHERE status <> 'deleting' AND id NOT IN "
            "(SELECT archive_id FROM case_archives WHERE case_id = :c) ORDER BY coalesce(parent_archive_id, id), id",
            c=scope.get("exclude_case") or 0,
        )
        narrow = scope.get("archives")
        return rows if narrow is None else [r for r in rows if r["id"] in narrow or r["parent_archive_id"] in narrow]
    raise ValueError(f"bad scope kind {kind}")


def scope_files(scope: dict, media_kinds: list[str] | None = None) -> list[dict[str, Any]]:
    """Distinct files in scope; each attributed to the first archive (scope order) holding it."""
    archives = scope_archives(scope)
    if not archives:
        return []
    order = {a["id"]: i for i, a in enumerate(archives)}
    tag_id = scope["id"] if scope["kind"] == "tag" else scope.get("tag_id")
    sql = (
        "SELECT af.sha256, af.archive_id, f.media_kind, f.size FROM archive_files af "
        "JOIN files f ON f.sha256 = af.sha256 WHERE af.archive_id = ANY(:ids)"
    )
    params: dict[str, Any] = {"ids": list(order)}
    if tag_id:
        sql += " AND af.sha256 IN (SELECT sha256 FROM file_tags WHERE tag_id = :t)"
        params["t"] = tag_id
    if media_kinds:
        sql += " AND f.media_kind = ANY(:mk)"
        params["mk"] = media_kinds
    seen: dict[str, dict] = {}
    for r in sorted(q(sql, **params), key=lambda r: order[r["archive_id"]]):
        seen.setdefault(r["sha256"], r)
    return list(seen.values())


def describe(scope: dict) -> str:
    kind = scope["kind"]
    if kind == "case":
        c = q1("SELECT case_number FROM cases WHERE id=:i", i=scope["id"])
        s = f"case {c['case_number'] if c else scope['id']}"
        if scope.get("tag_id"):
            t = q1("SELECT name FROM tags WHERE id=:i", i=scope["tag_id"])
            s += f" · narrowed to {t['name'] if t else '?'}"
        if scope.get("archives"):
            labels = [r["label"] for r in q("SELECT label FROM archives WHERE id = ANY(:i) ORDER BY id", i=list(scope["archives"]))]
            s += " · " + (", ".join(labels) if 0 < len(labels) <= 2 else f"{len(scope['archives'])} archive(s)")
        return s
    if kind == "archive":
        a = q1("SELECT label FROM archives WHERE id=:i", i=scope["id"])
        return f"data archive '{a['label'] if a else scope['id']}'"
    if kind == "all" and scope.get("archives"):
        labels = [r["label"] for r in q("SELECT label FROM archives WHERE id = ANY(:i) ORDER BY id", i=list(scope["archives"]))]
        return ", ".join(labels) if 0 < len(labels) <= 2 else f"{len(scope['archives'])} archives"
    if kind == "all":
        return "all other cases" if scope.get("exclude_case") else "all cases"
    t = q1("SELECT name FROM tags WHERE id=:i", i=scope["id"])
    return f"tag '{t['name'] if t else scope['id']}'"


def summary(scope: dict) -> dict:
    archives = scope_archives(scope)
    files = scope_files(scope)
    by_kind: dict[str, int] = {}
    for f in files:
        by_kind[f["media_kind"]] = by_kind.get(f["media_kind"], 0) + 1
    return {
        "label": describe(scope),
        "archives": [{"id": a["id"], "label": a["label"], "kind": a["kind"]} for a in archives],
        "n_archives": len(archives),
        "n_files": len(files),
        "by_kind": by_kind,
    }


def content_path(sha: str) -> Path | None:
    """Where the original bytes of a file can be read (evidence is only ever read)."""
    rows = q(
        "SELECT a.kind, a.source_path, a.id AS archive_id, af.rel_path, f.ext FROM archive_files af "
        "JOIN archives a ON a.id = af.archive_id JOIN files f ON f.sha256 = af.sha256 "
        "WHERE af.sha256 = :s ORDER BY a.id",
        s=sha,
    )
    for r in rows:
        if r["kind"] == "folder":
            p = Path(r["source_path"]) / r["rel_path"]
            if p.is_file():
                return p
        elif r["kind"] == "ufdr":
            p = CACHE_DIR / sha[:2] / f"{sha}{r['ext'] or ''}"
            if p.is_file():
                return p
        elif r["kind"] == "derived":
            p = DERIVED_DIR / str(r["archive_id"]) / r["rel_path"]
            if p.is_file():
                return p
    return None


def model_input_path(sha: str, media_kind: str) -> Path | None:
    if media_kind == "image":
        wp = work_path(sha)
        if wp.is_file():
            return wp
    return content_path(sha)

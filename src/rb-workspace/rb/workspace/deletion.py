"""Safe deletion: only RescueBox-maintained data is removed; evidence is never touched."""

from __future__ import annotations

import shutil

from rb.workspace.config import CACHE_DIR, DERIVED_DIR, managed_path, thumb_path, work_path
from rb.workspace.db import q, q1, x
from rb.workspace.jobs import JobContext, handler, submit


def _tree(aid: int) -> list[int]:
    ids, frontier = [aid], [aid]
    while frontier:
        kids = [r["id"] for r in q("SELECT id FROM archives WHERE parent_archive_id = ANY(:p)", p=frontier)]
        ids += kids
        frontier = kids
    return ids


def _unique_shas(ids: list[int]) -> list[str]:
    return [
        r["sha256"]
        for r in q(
            "SELECT DISTINCT sha256 FROM archive_files WHERE archive_id = ANY(:ids) "
            "AND sha256 NOT IN (SELECT sha256 FROM archive_files WHERE NOT (archive_id = ANY(:ids)))",
            ids=ids,
        )
    ]


def archive_preview(aid: int) -> dict:
    a = q1("SELECT * FROM archives WHERE id=:a", a=aid)
    if a is None:
        raise KeyError(aid)
    ids = _tree(aid)
    uniq = _unique_shas(ids)
    total = q1("SELECT count(DISTINCT sha256) AS n FROM archive_files WHERE archive_id = ANY(:ids)", ids=ids)["n"]  # type: ignore[index]
    derived = q("SELECT id, label FROM archives WHERE id = ANY(:ids) AND id <> :a", ids=ids, a=aid)
    verdicts = q1("SELECT count(*) AS n FROM verdicts WHERE sha256 = ANY(:s)", s=uniq)["n"]  # type: ignore[index]
    tags = q1("SELECT count(*) AS n FROM file_tags WHERE sha256 = ANY(:s)", s=uniq)["n"]  # type: ignore[index]
    cases = [r["case_number"] for r in q(
        "SELECT c.case_number FROM cases c JOIN case_archives ca ON ca.case_id=c.id WHERE ca.archive_id=:a", a=aid)]
    return {
        "archive": {"id": a["id"], "label": a["label"], "kind": a["kind"], "source_path": a["source_path"]},
        "is_derived": a["kind"] == "derived",
        "n_files": total,
        "n_unique": len(uniq),
        "n_shared": total - len(uniq),
        "derived": derived,
        "n_verdicts": verdicts,
        "n_tags": tags,
        "cases": cases,
    }


def _rm(path) -> None:
    p = managed_path(path)
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    elif p.exists():
        p.unlink()


@handler("delete_archive")
def run_delete_archive(ctx: JobContext) -> dict:
    aid = ctx.params["archive_id"]
    a = q1("SELECT label, kind FROM archives WHERE id=:a", a=aid)
    if a is None:
        return {"deleted": False}
    ids = _tree(aid)
    x("UPDATE archives SET status='deleting' WHERE id = ANY(:ids)", ids=ids)
    uniq = _unique_shas(ids)
    s_files = ctx.add_step("Remove thumbnails, working copies and extracted files", total=len(uniq))
    s_db = ctx.add_step("Remove database records")
    ctx.start(s_files)
    for sha in uniq:
        for p in (thumb_path(sha), work_path(sha)):
            _rm(p)
        for p in (CACHE_DIR / sha[:2]).glob(f"{sha}*"):
            _rm(p)
        ctx.advance(s_files)
    for i in ids:
        d = DERIVED_DIR / str(i)
        if d.exists():
            _rm(d)
    ctx.finish(s_files)
    ctx.start(s_db)
    x("DELETE FROM job_results WHERE sha256 = ANY(:s)", s=uniq)
    x("DELETE FROM archives WHERE id = ANY(:ids)", ids=ids)  # cascades archive_files, case links, lineage
    x("DELETE FROM files WHERE sha256 = ANY(:s)", s=uniq)  # cascades features, vectors, tags, verdicts
    ctx.finish(s_db, detail=f"{len(uniq)} file record(s) removed")
    return {"deleted": True, "label": a["label"], "n_removed": len(uniq), "archives_removed": len(ids)}


def case_preview(cid: int) -> dict:
    c = q1("SELECT * FROM cases WHERE id=:c", c=cid)
    if c is None:
        raise KeyError(cid)
    archives = q(
        "SELECT a.id, a.label, a.kind, (SELECT count(*) FROM case_archives o WHERE o.archive_id=a.id AND o.case_id<>:c) AS other_cases "
        "FROM archives a JOIN case_archives ca ON ca.archive_id=a.id WHERE ca.case_id=:c AND a.parent_archive_id IS NULL",
        c=cid,
    )
    verdicts = q1("SELECT count(*) AS n FROM verdicts WHERE case_id=:c", c=cid)["n"]  # type: ignore[index]
    return {
        "case": {"id": c["id"], "case_number": c["case_number"]},
        "archives": archives,
        "exclusive_archives": [a for a in archives if a["other_cases"] == 0],
        "n_verdicts": verdicts,
    }


def delete_case(cid: int, delete_archives: bool) -> list[int]:
    prev = case_preview(cid)
    x("DELETE FROM cases WHERE id=:c", c=cid)  # cascades verdicts, links, review sessions
    jobs = []
    if delete_archives:
        for a in prev["exclusive_archives"]:
            jobs.append(submit("delete_archive", f"Delete data archive '{a['label']}'", {"archive_id": a["id"]}))
    return jobs

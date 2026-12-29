"""REST API for the workspace, mounted at /api/workspace."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, Response

from rb.workspace import deletion, features, guide_changes, guide_undo, guided_tools, guides, hash_sets, importer, jobs, review, settings, texts
from rb.workspace.config import thumb_path, work_path
from rb.workspace.db import q, q1, x
from rb.workspace.exporters import EXPORTERS
from rb.workspace.scope import content_path, describe, scope_archives, summary
from rb.workspace.tools import TOOLS
from rb.workspace.transforms import TRANSFORMS
from rb.workspace import transforms as transforms_mod

router = APIRouter()


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(404, f"not found: {exc}")
    if isinstance(exc, ValueError):
        return HTTPException(409, str(exc))
    return HTTPException(500, str(exc))


@router.get("/health")
def health() -> dict:
    v = q1("SELECT version() AS pg, (SELECT extversion FROM pg_extension WHERE extname='vector') AS vector")
    running = q1("SELECT count(*) FILTER (WHERE status='running') AS running, count(*) FILTER (WHERE status='queued') AS queued FROM jobs")
    return {"ok": True, "postgres": v["pg"].split(",")[0], "pgvector": v["vector"], **running}  # type: ignore[index,dict-item]


# --- cases -------------------------------------------------------------------
@router.get("/cases")
def list_cases() -> list[dict]:
    return q(
        "SELECT c.*, (SELECT count(*) FROM case_archives ca JOIN archives a ON a.id=ca.archive_id WHERE ca.case_id=c.id AND a.parent_archive_id IS NULL) AS n_archives, "
        "(SELECT count(DISTINCT af.sha256) FROM case_archives ca JOIN archive_files af ON af.archive_id=ca.archive_id WHERE ca.case_id=c.id) AS n_files, "
        "(SELECT count(*) FROM verdicts v WHERE v.case_id=c.id) AS n_reviewed "
        "FROM cases c ORDER BY c.created_at DESC"
    )


@router.post("/cases")
def create_case(body: dict = Body(...)) -> dict:
    num = (body.get("case_number") or "").strip()
    if not num:
        raise HTTPException(422, "Case Number/ID is required")
    if q1("SELECT 1 FROM cases WHERE case_number=:n", n=num):
        raise HTTPException(409, f"Case '{num}' already exists")
    c = q1("INSERT INTO cases(case_number, investigators) VALUES (:n, :i) RETURNING *", n=num, i=body.get("investigators") or "")
    for aid in body.get("archive_ids") or []:
        _attach(c["id"], int(aid))  # type: ignore[index]
    return c  # type: ignore[return-value]


def _attach(cid: int, aid: int) -> None:
    x("INSERT INTO case_archives(case_id, archive_id) VALUES (:c, :a) ON CONFLICT DO NOTHING", c=cid, a=aid)
    # derived archives follow their parent
    x(
        "INSERT INTO case_archives(case_id, archive_id) SELECT :c, id FROM archives WHERE parent_archive_id=:a ON CONFLICT DO NOTHING",
        c=cid, a=aid,
    )


@router.get("/cases/{cid}")
def get_case(cid: int) -> dict:
    c = q1("SELECT * FROM cases WHERE id=:c", c=cid)
    if not c:
        raise HTTPException(404, "case not found")
    c["archives"] = list_archives(case_id=cid)
    c["n_reviewed"] = q1("SELECT count(*) AS n FROM verdicts WHERE case_id=:c", c=cid)["n"]  # type: ignore[index]
    return c


@router.patch("/cases/{cid}")
def patch_case(cid: int, body: dict = Body(...)) -> dict:
    if "case_number" in body:
        if q1("SELECT 1 FROM cases WHERE case_number=:n AND id<>:c", n=body["case_number"], c=cid):
            raise HTTPException(409, "case number taken")
        was = q1("SELECT case_number FROM cases WHERE id=:c", c=cid)
        x("UPDATE cases SET case_number=:n WHERE id=:c", n=body["case_number"], c=cid)
        if was:
            guides.relabel([r["archive_id"] for r in q("SELECT archive_id FROM case_archives WHERE case_id=:c", c=cid)], was["case_number"], body["case_number"])
    if "investigators" in body:
        x("UPDATE cases SET investigators=:n WHERE id=:c", n=body["investigators"], c=cid)
    return get_case(cid)


@router.put("/cases/{cid}/archives/{aid}")
def attach(cid: int, aid: int) -> dict:
    _attach(cid, aid)
    return {"ok": True}


@router.delete("/cases/{cid}/archives/{aid}")
def detach(cid: int, aid: int) -> dict:
    x(
        "DELETE FROM case_archives WHERE case_id=:c AND (archive_id=:a OR archive_id IN (SELECT id FROM archives WHERE parent_archive_id=:a))",
        c=cid, a=aid,
    )
    return {"ok": True}


@router.get("/cases/{cid}/deletion-preview")
def case_deletion_preview(cid: int) -> dict:
    try:
        return deletion.case_preview(cid)
    except KeyError as e:
        raise _err(e) from e


@router.delete("/cases/{cid}")
def delete_case(cid: int, delete_archives: bool = False) -> dict:
    return {"jobs": deletion.delete_case(cid, delete_archives)}


# --- archives ----------------------------------------------------------------
@router.get("/archives")
def list_archives(case_id: int | None = None) -> list[dict]:
    sql = (
        "SELECT a.*, (SELECT count(*) FROM archive_files af WHERE af.archive_id=a.id) AS n_files, "
        "(SELECT coalesce(sum(af.size),0) FROM archive_files af WHERE af.archive_id=a.id) AS bytes, "
        "(SELECT string_agg(c.case_number, ', ') FROM case_archives ca JOIN cases c ON c.id=ca.case_id WHERE ca.archive_id=a.id) AS cases, "
        "(SELECT coalesce(json_agg(json_build_object('id', c.id, 'case_number', c.case_number) ORDER BY c.case_number), CAST('[]' AS json)) "
        " FROM case_archives ca JOIN cases c ON c.id=ca.case_id WHERE ca.archive_id=a.id) AS case_refs, "
        # the job that is adding its files now
        "(SELECT max(j.id) FROM jobs j WHERE a.status='importing' AND j.type='import' AND j.status IN ('queued', 'running') "
        " AND CAST(j.params->>'archive_id' AS int)=a.id) AS import_job "
        "FROM archives a WHERE a.status <> 'deleting'"
    )
    if case_id:
        sql += " AND a.id IN (SELECT archive_id FROM case_archives WHERE case_id=:c)"
    sql += " ORDER BY coalesce(a.parent_archive_id, a.id), a.parent_archive_id NULLS FIRST, a.id"
    rows = q(sql, c=case_id)
    for r in rows:
        r["by_kind"] = {
            k["media_kind"]: k["n"]
            for k in q("SELECT f.media_kind, count(*) AS n FROM archive_files af JOIN files f ON f.sha256=af.sha256 WHERE af.archive_id=:a GROUP BY 1", a=r["id"])
        }
    return rows


@router.patch("/archives/{aid}")
def rename_archive(aid: int, body: dict = Body(...)) -> dict:
    label = (body.get("label") or "").strip()
    if not label:
        raise HTTPException(422, "A data archive needs a label")
    if q1("SELECT 1 FROM archives WHERE label=:l AND id<>:a", l=label, a=aid):
        raise HTTPException(409, f"A data archive named '{label}' already exists")
    x("UPDATE archives SET label=:l, description=coalesce(:d, description) WHERE id=:a", l=label, d=body.get("description"), a=aid)
    return {"ok": True}


@router.post("/archives/{aid}/review")
def review_archive(aid: int, body: dict = Body(default={})) -> dict:
    """Start a browse-and-tag review of one data archive (its ⋮ menu). body.mode: the mode last used on the Review page."""
    try:
        return review.session_for_archive(aid, body.get("mode") or "image")
    except KeyError as e:
        raise _err(e) from e


@router.get("/archives/{aid}/deletion-preview")
def archive_deletion_preview(aid: int) -> dict:
    try:
        return deletion.archive_preview(aid)
    except KeyError as e:
        raise _err(e) from e


@router.delete("/archives/{aid}")
def delete_archive(aid: int, confirm_label: str = Query(...)) -> dict:
    a = q1("SELECT label FROM archives WHERE id=:a", a=aid)
    if not a:
        raise HTTPException(404, "archive not found")
    if confirm_label != a["label"]:
        raise HTTPException(422, "Type the archive label exactly to confirm")
    return {"job_id": jobs.submit("delete_archive", f"Delete data archive '{a['label']}'", {"archive_id": aid})}


# --- import ------------------------------------------------------------------
@router.get("/imports/preview")
def import_preview(kind: str, path: str) -> dict:
    try:
        return importer.preview(kind, path)
    except Exception as e:  # noqa: BLE001
        raise _err(e) from e


@router.post("/imports")
def start_import(body: dict = Body(...)) -> dict:
    kind, path = body["kind"], os.path.expanduser(body["path"])
    if kind == "folder" and not Path(path).is_dir():
        raise HTTPException(404, f"Folder not found: {path}")
    if kind == "ufdr" and not Path(path).is_file():
        raise HTTPException(404, f"UFDR not found: {path}")
    label = (body.get("label") or "").strip() or (Path(path).name if kind == "folder" else Path(path).stem)
    try:
        aid = importer.create_archive(kind, path, label, body.get("description") or "", body.get("options") or {}, body.get("case_id"))
    except ValueError as e:
        raise _err(e) from e
    params = {"archive_id": aid, **({"guide": body["guide"]} if body.get("guide") else {})}
    jid = jobs.submit("import", f"Import '{label}'", params, case_id=body.get("case_id"))
    return {"archive_id": aid, "job_id": jid, "label": label}


@router.post("/archives/{aid}/resume")
def resume_import(aid: int, body: dict = Body(default={})) -> dict:
    """Finish an import that was canceled, failed or was interrupted."""
    try:
        return {"job_id": importer.resume(aid, body.get("case_id"), body.get("guide"))}
    except (KeyError, ValueError, FileNotFoundError) as e:
        raise _err(e) from e


# --- files -------------------------------------------------------------------
_PLACEHOLDER = {
    "audio": "♪", "video": "▶", "document": "DOC", "text": "TXT", "other": "FILE", "image": "IMG",
}


@router.get("/files/{sha}/thumb")
def file_thumb(sha: str):
    p = thumb_path(sha)
    if p.is_file():
        return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "max-age=31536000, immutable"})
    f = q1("SELECT media_kind, ext FROM files WHERE sha256=:s", s=sha)
    if not f:
        raise HTTPException(404)
    label = (f["ext"] or "").lstrip(".").upper() or _PLACEHOLDER.get(f["media_kind"], "FILE")
    icon = _PLACEHOLDER.get(f["media_kind"], "")
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='320' height='240'><rect width='100%' height='100%' fill='#e2e8f0'/>"
        f"<text x='50%' y='45%' font-size='54' text-anchor='middle' fill='#64748b' font-family='sans-serif'>{icon}</text>"
        f"<text x='50%' y='75%' font-size='26' text-anchor='middle' fill='#64748b' font-family='sans-serif'>{label}</text></svg>"
    )
    return Response(svg, media_type="image/svg+xml")


@router.get("/files/{sha}/full")
def file_full(sha: str):
    f = q1("SELECT media_kind, ext FROM files WHERE sha256=:s", s=sha)
    if not f:
        raise HTTPException(404)
    if f["media_kind"] == "image" and work_path(sha).is_file():
        return FileResponse(work_path(sha), media_type="image/jpeg")
    p = content_path(sha)
    if not p:
        raise HTTPException(404, "content not available")
    return FileResponse(p)


@router.get("/files/{sha}/text", response_class=PlainTextResponse)
def file_text(sha: str) -> str:
    p = content_path(sha)
    if not p:
        raise HTTPException(404)
    return p.read_text(encoding="utf-8", errors="ignore")[:20000]


TEXT_LIMIT = 100_000  # characters of each text sent to the reader


@router.get("/files/{sha}")
def file_detail(sha: str, case_id: int | None = None, with_text: bool = False, only_case: bool = False) -> dict:
    """only_case: leave out archives that aren't in the case (guided workflows), so other cases are never named."""
    f = q1("SELECT * FROM files WHERE sha256=:s", s=sha)
    if not f:
        raise HTTPException(404)
    f["copies"] = q(
        "SELECT a.id AS archive_id, a.label, a.kind, a.device_name, af.rel_path, af.device_path, af.deleted_state, af.mtime, "
        "(SELECT string_agg(c.case_number, ', ' ORDER BY c.case_number) FROM case_archives ca JOIN cases c ON c.id=ca.case_id WHERE ca.archive_id=a.id) AS cases "
        "FROM archive_files af JOIN archives a ON a.id=af.archive_id WHERE af.sha256=:s ORDER BY af.id",
        s=sha,
    )
    f["tags"] = q("SELECT t.id, t.name FROM file_tags ft JOIN tags t ON t.id=ft.tag_id WHERE ft.sha256=:s ORDER BY t.name", s=sha)
    f["features"] = {r["feature"]: {"status": r["status"], "payload": r["payload"]} for r in q("SELECT feature, status, payload FROM file_features WHERE sha256=:s", s=sha)}
    pdq = q1("SELECT bits::text AS b, quality FROM fv_pdq WHERE sha256=:s", s=sha)
    f["pdq"] = {"hex": format(int(pdq["b"], 2), "064x"), "quality": pdq["quality"]} if pdq else None
    f["faces"] = q1("SELECT count(*) AS n FROM face_detections WHERE sha256=:s", s=sha)["n"]  # type: ignore[index]
    f["derived_from"] = q(
        "SELECT a.id AS archive_id, l.source_sha256, l.transform_key, l.model, a.label FROM file_lineage l JOIN archives a ON a.id=l.derived_archive_id WHERE l.derived_sha256=:s", s=sha
    )
    f["derivatives"] = q(
        "SELECT a.id AS archive_id, l.derived_sha256, l.transform_key, l.model, a.label FROM file_lineage l JOIN archives a ON a.id=l.derived_archive_id WHERE l.source_sha256=:s", s=sha
    )
    if only_case and case_id:
        mine = {r["archive_id"] for r in q("SELECT archive_id FROM case_archives WHERE case_id=:c", c=case_id)}
        for k in ("copies", "derived_from", "derivatives"):
            f[k] = [r for r in f[k] if r["archive_id"] in mine]
        for r in f["copies"]:
            r.pop("cases")
    f["metadata"] = guides.photo_metadata(sha) if f["media_kind"] == "image" else {}
    # The texts this file can be read through (its own text, then generated ones), best first.
    f["texts"] = texts.texts_for([sha])[sha]
    if only_case and case_id:
        for t in f["texts"]:
            if t.get("archive_id") not in mine:
                t["archive"] = None
    for t in f["texts"]:
        t["mono"] = (t.get("ext") or "").lower() in texts.MONO_EXT
        if with_text:
            t["text"], t["total"] = texts.read_text(t["sha"], TEXT_LIMIT)
            t["truncated"] = t["total"] > len(t["text"])
            t["timestamps"] = t["via"] == "Transcript"
    if with_text and f["texts"]:
        pii = {r["sha256"]: r for r in q(
            "SELECT sha256, status, payload FROM file_features WHERE feature='pii' AND sha256 = ANY(:s)", s=[t["sha"] for t in f["texts"]])}
        for t in f["texts"]:
            r = pii.get(t["sha"])
            t["pii"] = (r["payload"] or {}) if r and r["status"] == "done" else ({"counts": {}} if r else None)
    if case_id:
        f["verdict"] = q1("SELECT * FROM verdicts WHERE case_id=:c AND sha256=:s", c=case_id, s=sha)
        if f["verdict"]:
            f["verdict"]["basis_text"] = review.basis_text(f["verdict"].get("basis"), f["verdict"].get("propagated_from"))
        # Hits on the file itself or on one of its texts (Search Text finds transcripts, not recordings).
        text_label = {t["sha"]: t["label"] for t in f["texts"] if t["sha"] != sha}
        f["found_by"] = q(
            "SELECT j.id AS job_id, j.title, j.params, r.sha256, r.score, r.signals, r.payload FROM job_results r JOIN jobs j ON j.id=r.job_id "
            "WHERE r.sha256 = ANY(:s) AND j.case_id=:c ORDER BY j.id DESC",
            s=[sha, *text_label], c=case_id,
        )
        for r in f["found_by"]:
            r["via"] = text_label.get(r["sha256"])
            r["snippet"] = (r.pop("payload") or {}).get("snippet")
            r["query"] = ((r.pop("params") or {}).get("params") or {}).get("query")
    return f


@router.get("/files/{sha}/path")
def file_path(sha: str) -> dict:
    """Where the original can be opened on this machine (the app runs on the investigator's computer)."""
    p = content_path(sha)
    if not p:
        raise HTTPException(404, "The original file is not available")
    return {"path": str(p)}


@router.post("/scope/summary")
def scope_summary(scope: dict = Body(...)) -> dict:
    return summary(scope)


# --- tools / transforms / plans -----------------------------------------------
@router.get("/tools")
def list_tools() -> list[dict]:
    return [{"key": t.key, "title": t.title, "summary": t.summary, "fields": t.fields, "kinds": t.kinds, **t.extra} for t in TOOLS.values() if t.section != "guided"]


@router.post("/tools/{key}/plan")
def tool_plan(key: str, body: dict = Body(...)) -> dict:
    t = TOOLS[key]
    p = features.plan(t.requires(body.get("params") or {}), body["scope"])
    p["tool_step"] = t.title
    p["scope_label"] = describe(body["scope"])
    return p


@router.get("/transforms")
def list_transforms() -> list[dict]:
    out = []
    for t in TRANSFORMS.values():
        ok, why = transforms_mod.availability(t)
        out.append({"key": t.key, "title": t.title, "summary": t.summary, "kinds": t.kinds, "available": ok, "reason": why, "model": t.model()})
    return out


@router.post("/transforms/{key}/plan")
def transform_plan(key: str, body: dict = Body(...)) -> dict:
    p = transforms_mod.plan(key, body["scope"], again=bool(body.get("again")))
    p["scope_label"] = describe(body["scope"])
    return p


# --- jobs ----------------------------------------------------------------------
@router.post("/jobs")
def create_job(body: dict = Body(...)) -> dict:
    t = body["type"]
    scope = body.get("scope")
    case_id = body.get("case_id") or (scope["id"] if scope and scope.get("kind") == "case" else None)
    if t == "tool":
        tool = TOOLS[body["tool"]]
        title = f"{tool.title} on {describe(scope)}"
        params = {"tool": tool.key, "params": body.get("params") or {}}
        key = tool.key
    elif t == "transform":
        tr = TRANSFORMS[body["transform"]]
        again = bool(body.get("again"))
        title = f"{tr.title} on {describe(scope)}" + (" (again, as a new archive)" if again else "")
        params = {"transform": tr.key, "again": again}
        key = tr.key
    elif t == "export":
        ex = EXPORTERS[body["exporter"]]
        title = f"Export {ex.title} ({describe(scope)})"
        params = {"exporter": ex.key, "out_dir": body.get("out_dir"), "options": body.get("options") or {}}
        key = ex.key
    else:
        raise HTTPException(422, f"unknown job type {t}")
    if body.get("guide"):  # started from a guided workflow: {"id", "step"}, so the finished job leads back to it
        params["guide"] = body["guide"]
    return {"job_id": jobs.submit(t, title, params, scope=scope, case_id=case_id, tool_key=key)}


@router.get("/jobs")
def list_jobs(limit: int = 50, active: bool = False, tool_key: str | None = None, type: str | None = None) -> list[dict]:  # noqa: A002
    """Newest first. active=true → queued/running only (the header indicator); tool_key/type narrow to one tool."""
    rows = q(
        "SELECT * FROM jobs WHERE (NOT :active OR status IN ('queued', 'running')) "
        "AND (CAST(:k AS text) IS NULL OR tool_key = :k) AND (CAST(:t AS text) IS NULL OR type = :t) "
        "ORDER BY id DESC LIMIT :l",
        active=active, k=tool_key, t=type, l=limit,
    )
    for r in rows:
        r["steps"] = q("SELECT * FROM job_steps WHERE job_id=:j ORDER BY idx", j=r["id"])
        _mark_reviewable(r)
    return rows


def _mark_reviewable(j: dict) -> dict:
    """reviewable: a finished Transform run that made output which still exists, so the UI offers Review."""
    s = j.get("result_summary") or {}
    if j.get("type") == "transform":
        j["reviewable"] = j.get("status") == "succeeded" and (s.get("made") or 0) > 0 and bool(review.transform_archives(j))
    return j


@router.get("/jobs/{jid}")
def job_detail(jid: int) -> dict:
    j = jobs.get_job(jid)
    if not j:
        raise HTTPException(404)
    return _mark_reviewable(j)


@router.post("/jobs/{jid}/cancel")
def cancel_job(jid: int) -> dict:
    jobs.cancel(jid)
    return {"ok": True}


@router.post("/jobs/{jid}/review")
def review_job_output(jid: int, body: dict = Body(default={})) -> dict:
    """Start a text review of what a finished Transform run generated. body.case_id: the case open in the UI."""
    j = jobs.get_job(jid)
    if not j:
        raise HTTPException(404, f"Job {jid} not found")
    if j["type"] != "transform" or j["status"] != "succeeded":
        raise HTTPException(409, "Only a finished Transform run can be reviewed this way")
    try:
        return review.session_for_transform(j, body.get("case_id"))
    except ValueError as e:
        raise _err(e) from e


@router.get("/jobs/{jid}/results")
def job_results(jid: int, offset: int = 0, limit: int = 200) -> dict:
    job = q1("SELECT scope FROM jobs WHERE id=:j", j=jid) or {}
    # the same content may be in several cases: name the archive this job searched
    searched = [a["id"] for a in scope_archives(job["scope"])] if (job.get("scope") or {}).get("kind") else []
    rows = q(
        "SELECT r.*, f.media_kind, f.ext, w.label AS archive, w.rel_path FROM job_results r JOIN files f ON f.sha256=r.sha256 "
        "LEFT JOIN LATERAL (SELECT a.label, af.rel_path FROM archive_files af JOIN archives a ON a.id=af.archive_id WHERE af.sha256=r.sha256 "
        "ORDER BY (a.id = ANY(:s)) DESC, af.id LIMIT 1) w ON true WHERE r.job_id=:j ORDER BY r.rank OFFSET :o LIMIT :l",
        s=searched, j=jid, o=offset, l=limit,
    )
    # a transcript or extracted text counts toward the original file: tags go there
    roots = texts.roots([r["sha256"] for r in rows if r["media_kind"] == "text"])
    for r in rows:
        r["evidence"] = (roots.get(r["sha256"]) or [r["sha256"]])[0]
    tags: dict[str, list[str]] = {}
    for r in q("SELECT ft.sha256, t.name FROM file_tags ft JOIN tags t ON t.id = ft.tag_id WHERE ft.sha256 = ANY(:s) ORDER BY t.name",
               s=[r["evidence"] for r in rows]):
        tags.setdefault(r["sha256"], []).append(r["name"])
    for r in rows:
        r["tags"] = tags.get(r["evidence"], [])
    total = q1("SELECT count(*) AS n FROM job_results WHERE job_id=:j", j=jid)["n"]  # type: ignore[index]
    return {"total": total, "rows": rows}


# --- tags ----------------------------------------------------------------------
@router.get("/tags")
def list_tags() -> list[dict]:
    return q("SELECT t.*, (SELECT count(*) FROM file_tags ft WHERE ft.tag_id=t.id) AS n_files FROM tags t ORDER BY t.name")


@router.get("/tags/files")
def tags_with_files(ids: str) -> list[dict]:
    """These tags with the files they're on; a tag without files is left out."""
    return q("SELECT t.id, t.name, count(*) AS n_files, array_agg(ft.sha256) AS files FROM tags t JOIN file_tags ft ON ft.tag_id = t.id "
             "WHERE t.id = ANY(:i) GROUP BY t.id, t.name ORDER BY t.name", i=[int(i) for i in ids.split(",") if i])


@router.post("/tags")
def create_tag(body: dict = Body(...)) -> dict:
    name = body["name"].strip()
    if not name:
        raise HTTPException(422, "Tag name is required")
    x("INSERT INTO tags(name) VALUES (:n) ON CONFLICT (name) DO NOTHING", n=name)
    return q1("SELECT * FROM tags WHERE name=:n", n=name)  # type: ignore[return-value]


@router.post("/tags/{tid}/files")
def tag_files(tid: int, body: dict = Body(...)) -> dict:
    shas = body.get("sha256s") or []
    new = q("INSERT INTO file_tags(sha256, tag_id) SELECT DISTINCT s, CAST(:t AS int) FROM unnest(CAST(:s AS text[])) s ON CONFLICT DO NOTHING RETURNING sha256", s=shas, t=tid)
    return {"tagged": len(shas), "new": [r["sha256"] for r in new]}


@router.delete("/tags/{tid}/files")
def untag_files(tid: int, body: dict = Body(...)) -> dict:
    for s in body.get("sha256s") or []:
        x("DELETE FROM file_tags WHERE sha256=:s AND tag_id=:t", s=s, t=tid)
    return {"ok": True}


@router.delete("/tags/{tid}")
def delete_tag(tid: int) -> dict:
    x("DELETE FROM tags WHERE id=:t", t=tid)
    return {"ok": True}


# --- review --------------------------------------------------------------------
@router.get("/review/filters")
def review_filters() -> list[dict]:
    return [
        {"key": f.key, "label": f.label, "kind": f.kind, "requires": [features.FEATURES[r].label for r in f.requires], "case_only": f.case_only,
         "params": list(f.params), "modes": list(f.modes)}
        for f in review.FILTERS.values()
    ]


def _mode(body: dict) -> tuple[str, bool]:
    mode = body.get("mode") or "image"
    if mode not in review.MODES:
        raise HTTPException(422, f"Review mode must be one of {', '.join(review.MODES)}")
    return mode, bool(body.get("include_textless"))


@router.post("/review/plan")
def review_plan(body: dict = Body(...)) -> dict:
    mode, textless = _mode(body)
    return review.funnel(body["scope"], body.get("filters") or [], mode, textless)


@router.post("/review/sessions")
def review_session(body: dict = Body(...)) -> dict:
    scope, stack = body["scope"], bool(body.get("stack", True))
    mode, textless = _mode(body)
    filters = review.active_filters(scope, body.get("filters") or [], mode)
    required = sorted({r for f in filters for r in review.FILTERS[f["key"]].requires})
    if required and features.plan(required, scope)["needs_prep"]:
        jid = jobs.submit("review_prepare", f"Prepare review of {describe(scope)}",
                          {"filters": filters, "stack": stack, "mode": mode, "include_textless": textless}, scope=scope,
                          case_id=scope["id"] if scope["kind"] == "case" else None)
        return {"job_id": jid}
    return {"session_id": review.create_session(scope, filters, stack, mode, textless)}


@router.post("/review/results")
def review_results(body: dict = Body(...)) -> dict:
    """Open what a search found, or a list of files, in Review."""
    mode, _ = _mode(body)
    try:
        return {"session_id": review.session_for_results(int(body["case_id"]), body.get("job_id"), body.get("shas"), mode, bool(body.get("verdicts", True)), body.get("options"))}
    except KeyError as e:
        raise _err(e) from e


def _csv(value: str | None, cast=str) -> list | None:
    """Absent = no filter (None); present but empty = nothing selected ([])."""
    return None if value is None else [cast(v) for v in value.split(",") if v]


@router.get("/review/sessions/{sid}")
def review_items(sid: int, status: str = "all", archives: str | None = None, vias: str | None = None, only_case: bool = False, tucked: bool = False) -> dict:
    try:
        return review.session_items(sid, status, _csv(archives, int), _csv(vias), only_case, tucked)
    except KeyError as e:
        raise _err(e) from e


@router.put("/verdicts")
def put_verdict(body: dict = Body(...)) -> dict:
    if not body.get("case_id"):
        raise HTTPException(422, "Verdicts belong to a case: archive and tag reviews are browse-and-tag only")
    review.set_verdict(int(body["case_id"]), body["sha256"], body.get("category"), body.get("note"), body.get("members"), body.get("reviewer"),
                       body.get("basis"))
    return {"ok": True}


@router.delete("/verdicts")
def delete_verdict(case_id: int, sha256: str) -> dict:
    review.clear_verdict(case_id, sha256)
    return {"ok": True}


# --- guided workflows -----------------------------------------------------------
@router.get("/guides")
def list_guides(open_only: bool = True) -> list[dict]:
    return guides.listing(open_only)


@router.post("/guides")
def create_guide(body: dict = Body(...)) -> dict:
    try:
        return guides.create(body["workflow"], int(body["case_id"]), body["step"])
    except ValueError as e:
        raise _err(e) from e


def _guide(gid: int) -> dict:
    g = guide_changes.view(guides.get(gid))
    return {**g, "undo": guide_undo.latest(g)}


@router.get("/guides/{gid}")
def get_guide(gid: int) -> dict:
    try:
        return _guide(gid)
    except KeyError as e:
        raise _err(e) from e


@router.patch("/guides/{gid}")
def patch_guide(gid: int, body: dict = Body(...)) -> dict:
    try:
        guides.update(gid, body.get("step"), body.get("done"), body.get("state"), body.get("finished"), body.get("keep"), body.get("mark"), body.get("change"))
        return _guide(gid)
    except KeyError as e:
        raise _err(e) from e


@router.post("/guides/{gid}/undo")
def undo_in_guide(gid: int, body: dict = Body(...)) -> dict:
    """Take back the latest change to a choice. body.id: the change that is meant."""
    try:
        return guide_undo.take_back(guides.get(gid), body["id"])
    except (KeyError, ValueError) as e:
        raise _err(e) from e


@router.post("/guides/{gid}/put-back")
def put_back_in_guide(gid: int, body: dict = Body(...)) -> dict:
    """Add files again that an undo took out of the case, without processing them again. {} if they have to be imported."""
    try:
        return guide_undo.put_back(guides.get(gid), body["path"]) or {}
    except KeyError as e:
        raise _err(e) from e


@router.post("/guides/{gid}/case")
def change_guide_case(gid: int, body: dict = Body(...)) -> dict:
    try:
        return guides.change_case(gid, int(body["case_id"]), body["step"], bool(body.get("move_files")))
    except KeyError as e:
        raise _err(e) from e


@router.delete("/guides/{gid}")
def delete_guide(gid: int) -> dict:
    """Forget a workflow's progress. The case, its archives, tags and verdicts stay."""
    guides.delete(gid)
    return {"ok": True}


@router.post("/cases/{cid}/facts")
def case_facts(cid: int, body: dict = Body(default={})) -> dict:
    return guides.facts(cid, body.get("archives"))


@router.post("/cases/{cid}/files")
def case_files(cid: int, body: dict = Body(default={})) -> list[dict]:
    keys = ("categories", "known", "tag_id", "archives", "shas", "kinds")
    return guides.files(cid, **{k: body[k] for k in keys if body.get(k) is not None})


@router.post("/cases/{cid}/details")
def case_details(cid: int, body: dict = Body(default={})) -> list[dict]:
    return guides.details(cid, body.get("archives"))


@router.post("/query-image")
def query_image(body: dict = Body(...)) -> dict:
    try:
        return guides.query_image(body.get("path") or "")
    except (ValueError, OSError) as e:
        raise HTTPException(422, str(e)) from e


@router.get("/jobs/{jid}/matches")
def job_matches(jid: int, case_id: int) -> list[dict]:
    return guides.closest_matches(jid, case_id)


@router.get("/signs")
def list_signs() -> dict[str, str]:
    return {k: v[0] for k, v in guided_tools.SIGNS.items()}


@router.get("/hash-sets")
def list_hash_sets(purpose: str | None = None) -> list[dict]:
    return hash_sets.listing(purpose)


@router.post("/hash-sets")
def load_hash_set(body: dict = Body(...)) -> dict:
    try:
        return hash_sets.load(body.get("name") or "", body.get("purpose") or "known", body.get("path"), body.get("text"), body.get("case_id"),
                              bool(body.get("keep_old")))
    except (ValueError, OSError) as e:
        raise _err(e) from e


@router.delete("/hash-sets/{sid}")
def delete_hash_set(sid: int, keep_old: bool = False) -> dict:
    (hash_sets.set_aside if keep_old else hash_sets.delete)(sid)
    return {"ok": True}


# --- export / settings / fs ----------------------------------------------------------
@router.get("/exporters")
def list_exporters() -> list[dict]:
    return [{"key": e.key, "title": e.title, "summary": e.summary, "scopes": e.scopes, "options": e.options} for e in EXPORTERS.values() if not e.hidden]


@router.get("/settings")
def get_settings() -> list[dict]:
    return settings.get_all()


@router.put("/settings/{key}")
def put_setting(key: str, body: dict = Body(...)) -> dict:
    try:
        settings.put(key, body["value"])
    except KeyError as e:
        raise _err(e) from e
    return {"ok": True}


@router.delete("/settings/{key}")
def reset_setting(key: str) -> dict:
    settings.reset(key)
    return {"ok": True}


@router.get("/fs/list")
def fs_list(path: str = "~", files: bool = True) -> dict[str, Any]:
    p = Path(path).expanduser().resolve()
    while not p.is_dir() and p != p.parent:  # a remembered folder may have been moved or deleted
        p = p.parent
    try:
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    dirs = [e.name for e in entries if e.is_dir() and not e.name.startswith(".")]
    fl = [e.name for e in entries if files and e.is_file() and not e.name.startswith(".")]
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "dirs": dirs, "files": fl[:500]}

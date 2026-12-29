"""Import a folder or a UFDR as a labeled data archive (runs as a job)."""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from rb.workspace import features
from rb.workspace.config import CACHE_DIR, thumb_path
from rb.workspace.db import jdump, q, q1, x, xmany
from rb.workspace.jobs import JobContext, handler, submit
from rb.workspace.media import SKIP_NAMES, audio_duration, digests, image_derivatives, media_kind
from rb.workspace.ufdr import index_ufdr, open_zip

IMPORT_FEATURES = ["semantic", "private", "essay"]


def _walk(root: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            if fn in SKIP_NAMES or fn.startswith("._"):
                continue
            out.append(Path(dirpath) / fn)
    return out


def preview(kind: str, path: str) -> dict:
    p = Path(path).expanduser()
    if kind == "folder":
        if not p.is_dir():
            raise FileNotFoundError(f"Folder not found: {p}")
        files = _walk(p)
        kinds = Counter(media_kind(f.name) for f in files)
        return {"default_label": p.name, "n_files": len(files), "by_kind": dict(kinds), "device_name": None}
    if not p.is_file():
        raise FileNotFoundError(f"UFDR not found: {p}")
    idx = index_ufdr(p)
    kinds = Counter(media_kind(m.zip_member) for m in idx.members)
    return {"default_label": p.stem, "n_files": len(idx.members), "by_kind": dict(kinds), "device_name": idx.device_name}


def create_archive(kind: str, path: str, label: str, description: str, options: dict, case_id: int | None) -> int:
    if q1("SELECT 1 FROM archives WHERE label = :l", l=label):
        raise ValueError(f"A data archive named '{label}' already exists")
    row = q1(
        "INSERT INTO archives(label, description, kind, source_path, options) "
        "VALUES (:l, :d, :k, :p, CAST(:o AS jsonb)) RETURNING id",
        l=label, d=description, k=kind, p=str(Path(path).expanduser()), o=jdump(options),
    )
    aid = row["id"]  # type: ignore[index]
    if case_id:
        x("INSERT INTO case_archives(case_id, archive_id) VALUES (:c, :a) ON CONFLICT DO NOTHING", c=case_id, a=aid)
    return aid


def resume(aid: int, case_id: int | None = None, guide: dict | None = None) -> int:
    """Run an import that didn't finish again. What was already worked out about the files is kept."""
    a = q1("SELECT label, kind, source_path FROM archives WHERE id = :a", a=aid)
    if a is None:
        raise KeyError(aid)
    src = Path(a["source_path"])
    if not (src.is_file() if a["kind"] == "ufdr" else src.is_dir()):
        raise FileNotFoundError(f"RescueBox can't find the original files any more: {src}")
    if not x("UPDATE archives SET status = 'importing' WHERE id = :a AND status = 'failed'", a=aid):
        raise ValueError(f"'{a['label']}' is already added or being added")
    return submit("import", f"Import '{a['label']}'", {"archive_id": aid, **({"guide": guide} if guide else {})}, case_id=case_id)


def _upsert_file(sha, sha1, md5, size, name, kind, duration=None):
    x(
        "INSERT INTO files(sha256, sha1, md5, size, ext, media_kind, duration_s) VALUES (:s, :s1, :m, :sz, :e, :k, :d) "
        "ON CONFLICT (sha256) DO NOTHING",
        s=sha, s1=sha1, m=md5, sz=size, e=Path(name).suffix.lower(), k=kind, d=duration,
    )


@handler("import")
def run_import(ctx: JobContext) -> dict:
    aid = ctx.params["archive_id"]
    a = q1("SELECT * FROM archives WHERE id = :a", a=aid)
    if a is None:
        raise RuntimeError("archive vanished")
    opts = a["options"] or {}
    src = Path(a["source_path"])
    is_ufdr = a["kind"] == "ufdr"

    s_read = ctx.add_step("Read UFDR" if is_ufdr else "Read folder")
    s_dig = ctx.add_step("SHA-256 + SHA-1" + (" + MD5" if opts.get("md5", True) else ""))
    s_thumb = ctx.add_step("Thumbnails" + (" + PDQ hash" if opts.get("pdq", True) else ""))
    feat_steps = {k: ctx.add_step(features.FEATURES[k].label) for k in IMPORT_FEATURES if opts.get(k)}

    # 1. read --------------------------------------------------------------
    ctx.start(s_read)
    if is_ufdr:
        idx = index_ufdr(src)
        entries = [(m.zip_member, m) for m in idx.members]
        x(
            "UPDATE archives SET device_name = :d, report_meta = CAST(:m AS jsonb) WHERE id = :a",
            d=idx.device_name, m=jdump(idx.meta), a=aid,
        )
    else:
        entries = [(str(p.relative_to(src).as_posix()), p) for p in _walk(src)]
    kinds = Counter(media_kind(n) for n, _ in entries)
    ctx.finish(s_read, detail=f"{len(entries)} files found (" + ", ".join(f"{v} {k}" for k, v in kinds.most_common()) + ")")

    # 2. digests -----------------------------------------------------------
    ctx.start(s_dig, total=len(entries))
    rows, mismatches = [], 0
    zf = open_zip(src) if is_ufdr else None
    for name, ent in entries:
        kind = media_kind(name)
        if zf is not None:
            with zf.open(ent.zip_member) as fh:
                sha, sha1, md5, size = digests(fh)
            dest = CACHE_DIR / sha[:2] / f"{sha}{Path(name).suffix.lower()}"
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(ent.zip_member) as fh, open(dest, "wb") as out:
                    out.write(fh.read())
            readable = dest
            if ent.report_md5 and ent.report_md5 != md5:
                mismatches += 1
            mtime = ent.mtime
            row = {
                "dp": ent.device_path, "fs": ent.fs_name, "del": ent.deleted_state, "rmd5": ent.report_md5,
            }
        else:
            with open(ent, "rb") as fh:
                sha, sha1, md5, size = digests(fh)
            readable = ent
            mtime = datetime.fromtimestamp(ent.stat().st_mtime, tz=timezone.utc).isoformat()
            row = {"dp": None, "fs": None, "del": None, "rmd5": None}
        dur = audio_duration(readable) if kind in ("audio", "video") else None
        _upsert_file(sha, sha1, md5 if opts.get("md5", True) else None, size, name, kind, dur)
        rows.append({"a": aid, "s": sha, "r": name, "sz": size, "mt": mtime, **row})
        ctx.advance(s_dig)
    if zf is not None:
        zf.close()
    xmany(
        "INSERT INTO archive_files(archive_id, sha256, rel_path, device_path, fs_name, size, mtime, deleted_state, report_md5) "
        "VALUES (:a, :s, :r, :dp, :fs, :sz, CAST(:mt AS timestamptz), :del, :rmd5) ON CONFLICT (archive_id, rel_path) DO NOTHING",
        rows,
    )
    ctx.finish(s_dig, detail=f"{len(rows)} files" + (f"; {mismatches} MD5 mismatch(es) vs report" if mismatches else (
        "; report MD5s verified" if is_ufdr else "")))

    # 3. thumbnails + PDQ (one decode) ---------------------------------------
    images = q(
        "SELECT DISTINCT af.sha256 FROM archive_files af JOIN files f ON f.sha256 = af.sha256 "
        "WHERE af.archive_id = :a AND f.media_kind = 'image'",
        a=aid,
    )
    want_pdq = bool(opts.get("pdq", True))
    have_pdq = features.ledger([r["sha256"] for r in images], ["pdq"])
    ctx.start(s_thumb, total=len(images))
    failed = 0
    from rb.workspace.scope import content_path

    for r in images:
        sha = r["sha256"]
        need_pdq = want_pdq and (sha, "pdq") not in have_pdq
        if thumb_path(sha).exists() and not need_pdq:
            ctx.advance(s_thumb)
            continue
        src_path = content_path(sha)
        try:
            d = image_derivatives(sha, src_path, need_pdq)  # type: ignore[arg-type]
            x("UPDATE files SET width=:w, height=:h WHERE sha256=:s", w=d["width"], h=d["height"], s=sha)
            if need_pdq:
                x(
                    "INSERT INTO fv_pdq(sha256, bits, quality) VALUES (:s, CAST(:b AS bit(256)), :q) ON CONFLICT (sha256) DO NOTHING",
                    s=sha, b=d["pdq_bits"], q=d["pdq_quality"],
                )
                x(
                    "INSERT INTO file_features(sha256, feature, status, payload) VALUES (:s, 'pdq', 'done', CAST(:p AS jsonb)) "
                    "ON CONFLICT DO NOTHING",
                    s=sha, p=jdump({"quality": d["pdq_quality"]}),
                )
        except Exception as exc:  # noqa: BLE001
            failed += 1
            x(
                "INSERT INTO file_features(sha256, feature, status, error) VALUES (:s, 'pdq', 'failed', :e) ON CONFLICT DO NOTHING",
                s=sha, e=str(exc)[:300],
            )
        ctx.advance(s_thumb)
    ctx.finish(s_thumb, detail=f"{len(images)} images" + (f"; {failed} could not be decoded" if failed else ""))

    # 4. optional hashes -----------------------------------------------------
    files = q(
        "SELECT DISTINCT af.sha256, f.media_kind FROM archive_files af JOIN files f ON f.sha256 = af.sha256 WHERE af.archive_id = :a",
        a=aid,
    )
    for key, idx_ in feat_steps.items():
        ok, why = features.FEATURES[key].available()
        if not ok:
            ctx.start(idx_)
            ctx.finish(idx_, status="skipped", detail=why)
            continue
        applicable = [f for f in files if f["media_kind"] in features.FEATURES[key].kinds]
        ctx.start(idx_, total=len(applicable))
        counts = features.compute(key, applicable, on_progress=lambda n, i=idx_: ctx.advance(i, n))
        ctx.finish(idx_, detail=", ".join(f"{v} {k}" for k, v in counts.items() if v) or "already done")

    x("UPDATE archives SET status='ready', ingested_at=now() WHERE id=:a", a=aid)
    n = q1("SELECT count(*) AS n FROM archive_files WHERE archive_id=:a", a=aid)["n"]  # type: ignore[index]
    cases = [r["case_number"] for r in q(
        "SELECT c.case_number FROM cases c JOIN case_archives ca ON ca.case_id=c.id WHERE ca.archive_id=:a", a=aid)]
    return {"archive_id": aid, "label": a["label"], "n_files": n, "cases": cases, "md5_mismatches": mismatches}

"""Transform: turn data archives into derived data archives (text outputs with lineage)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rb.workspace import features, settings
from rb.workspace.config import DERIVED_DIR
from rb.workspace.db import jdump, q, q1, x
from rb.workspace.jobs import JobContext, handler
from rb.workspace.scope import model_input_path, scope_archives, scope_files


@dataclass
class Transform:
    key: str
    title: str
    summary: str
    suffix: str  # derived archive label suffix
    kinds: tuple[str, ...]
    default_s: float
    load_s: float
    model: Callable[[], str]
    fn: Callable[[Path, dict], str]
    available: Callable[[], tuple[bool, str]]
    fields: list[dict]


_cache: dict = {}


def _whisper():
    if "whisper" not in _cache:
        from audio_transcription.model import ensure_whisper_model_downloaded
        from faster_whisper import WhisperModel

        _cache["whisper"] = WhisperModel(ensure_whisper_model_downloaded("base"), device="cpu", compute_type="int8")
    return _cache["whisper"]


def _transcribe(path: Path, ctx_extra: dict) -> str:
    segments, info = _whisper().transcribe(str(path))
    lines = []
    for seg in segments:  # lazy generator; cancel checks happen between files
        lines.append(f"[{seg.start:7.1f}s] {seg.text.strip()}")
    return f"Language: {info.language}\n\n" + "\n".join(lines) + "\n"


def _describe(path: Path, _extra: dict) -> str:
    from image_summary.model import describe_image

    return describe_image(settings.get("describe_model"), str(path)).strip() + "\n"


def _extract_text(path: Path, _extra: dict) -> str:
    from text_summary.text_parser import PARSERS

    parser = PARSERS.get(path.suffix.lower())
    if parser is None:
        if path.suffix.lower() == ".docx":
            import zipfile
            import re

            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            return re.sub(r"<[^>]+>", " ", xml)
        return path.read_text(encoding="utf-8", errors="ignore")
    return parser(path)


def _summarize(path: Path, _extra: dict) -> str:
    from text_summary.model import summarize

    text = _extract_text(path, {}) if path.suffix.lower() != ".txt" else path.read_text(encoding="utf-8", errors="ignore")
    return summarize(settings.get("summary_model"), text[:12000]).strip() + "\n"


def _ollama(model_key: str):
    return lambda: features._ollama_has(settings.get(model_key))


def _whisper_ok() -> tuple[bool, str]:
    try:
        from audio_transcription.model import _flat_model_dir, whisper_cache_dir, _model_dir_is_ready

        ok = _model_dir_is_ready(_flat_model_dir(whisper_cache_dir(), "base"))
        return ok, "" if ok else "Whisper base model is not downloaded"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


TRANSFORMS: dict[str, Transform] = {
    t.key: t
    for t in [
        Transform(
            "transcribe_audio", "Transcribe Audio", "Speech to text for audio and video files (Whisper).",
            "Transcripts", ("audio", "video"), 0.15, 4.0, lambda: "whisper-base", _transcribe, _whisper_ok, [],
        ),
        Transform(
            "describe_images", "Describe Images", "Write a text description of each image (Ollama vision model).",
            "Descriptions", ("image",), 4.0, 5.0, lambda: settings.get("describe_model"), _describe, _ollama("describe_model"), [],
        ),
        Transform(
            "extract_text", "Extract Document Text", "Pull plain text out of PDFs, Word and text documents.",
            "Document text", ("document",), 0.3, 0.0, lambda: "pypdf2", _extract_text, lambda: (True, ""), [],
        ),
        Transform(
            "summarize_docs", "Summarize Documents", "Short summaries of documents and text files (Ollama).",
            "Summaries", ("document", "text"), 8.0, 4.0, lambda: settings.get("summary_model"), _summarize, _ollama("summary_model"), [],
        ),
    ]
}


_AVAIL: dict[str, tuple[float, tuple[bool, str]]] = {}
AVAIL_MAX_AGE_S = 30.0


def availability(t: Transform, max_age: float = AVAIL_MAX_AGE_S) -> tuple[bool, str]:
    """t.available(), cached briefly: the checks import model libraries (seconds on a cold start) and ask Ollama."""
    import time

    hit = _AVAIL.get(t.key)
    if hit and time.monotonic() - hit[0] < max_age:
        return hit[1]
    res = t.available()
    _AVAIL[t.key] = (time.monotonic(), res)
    return res


def warm_availability() -> None:
    """Run every check once at startup (in a thread) so the first Transform page view is fast."""
    for t in TRANSFORMS.values():
        try:
            availability(t, 0)
        except Exception:  # noqa: BLE001, S112 — the page re-checks on demand
            continue


def _model_tag(model: str) -> str:
    return model.split("/")[-1].replace(":latest", "")


def derived_label(parent_label: str, t: Transform) -> str:
    return f"{parent_label} › {t.suffix} ({_model_tag(t.model())})"


def _latest_derived(parent_id: int, t: Transform) -> dict | None:
    """The newest derived archive of this parent for this transform + model (an incremental run extends it).

    Matching is on all of transform_params, so running with different options gives a separate archive.
    """
    return q1(
        "SELECT id, label FROM archives WHERE parent_archive_id = :p AND transform_key = :k "
        "AND transform_params = CAST(:tp AS jsonb) ORDER BY id DESC LIMIT 1",
        p=parent_id, k=t.key, tp=jdump({"model": t.model()}),
    )


def _next_label(parent_label: str, t: Transform) -> str:
    base = derived_label(parent_label, t)
    label, n = base, 2
    while q1("SELECT 1 FROM archives WHERE label = :l", l=label):
        label = f"{base} #{n}"
        n += 1
    return label


def _sources(scope: dict, t: Transform, again: bool = False) -> list[tuple[dict, list[dict], dict | None]]:
    """(source archive, files needing output, derived archive to extend) for each archive in scope with applicable files.

    again=True: every applicable file, into a new derived archive (the existing ones are left as they are).
    """
    files = scope_files(scope, list(t.kinds))
    out = []
    for a in scope_archives(scope):
        if a["kind"] == "derived" and a["transform_key"] == t.key:
            continue
        afiles = [f for f in files if f["archive_id"] == a["id"]]
        if not afiles:
            continue
        d = None if again else _latest_derived(a["id"], t)
        if d:
            done = {r["source_sha256"] for r in q("SELECT source_sha256 FROM file_lineage WHERE derived_archive_id = :d", d=d["id"])}
            afiles = [f for f in afiles if f["sha256"] not in done]
        out.append((a, afiles, d))
    return out


def _units(t: Transform, files: list[dict]) -> float:
    """Work units: audio seconds for transcription, files otherwise."""
    if t.key != "transcribe_audio" or not files:
        return float(len(files))
    rows = q("SELECT coalesce(sum(coalesce(duration_s, 60)), 0) AS s FROM files WHERE sha256 = ANY(:s)", s=[f["sha256"] for f in files])
    return float(rows[0]["s"])


def plan(key: str, scope: dict, again: bool = False) -> dict:
    t = TRANSFORMS[key]
    ok, why = availability(t)
    rows = q("SELECT ewma_s, samples FROM feature_stats WHERE feature = :f", f=f"tx:{key}")
    per, measured = (rows[0]["ewma_s"], True) if rows and rows[0]["samples"] else (t.default_s, False)
    groups, total = [], 0.0
    for a, todo, d in _sources(scope, t, again):
        eta = _units(t, todo) * per
        total += eta
        groups.append({
            "archive": {"id": a["id"], "label": a["label"]},
            "derived_label": d["label"] if d else _next_label(a["label"], t),
            "new_archive": d is None,
            "missing": len(todo),
            "eta_s": round(eta, 1),
        })
    if total:
        total += t.load_s
    return {
        "groups": groups, "total_eta_s": round(total, 1), "rough": not measured,
        "unavailable": [] if ok else [{"feature": key, "label": t.title, "reason": why}],
        "needs_work": any(g["missing"] for g in groups),
        "again": again,
    }


def _ensure_derived(parent: dict, t: Transform, existing: dict | None) -> int:
    model = t.model()
    if existing:
        aid = existing["id"]
    else:
        label = _next_label(parent["label"], t)
        aid = q1(
            "INSERT INTO archives(label, description, kind, parent_archive_id, transform_key, transform_params, status, device_name) "
            "VALUES (:l, :d, 'derived', :p, :k, CAST(:tp AS jsonb), 'ready', :dev) RETURNING id",
            l=label, d=f"{t.title} of {parent['label']}", p=parent["id"], k=t.key, tp=jdump({"model": model}),
            dev=parent["device_name"],
        )["id"]  # type: ignore[index]
    # auto-attach to every case that holds the parent
    x(
        "INSERT INTO case_archives(case_id, archive_id) SELECT case_id, :d FROM case_archives WHERE archive_id = :p ON CONFLICT DO NOTHING",
        d=aid, p=parent["id"],
    )
    return aid


@handler("transform")
def run_transform(ctx: JobContext) -> dict:
    import time

    t = TRANSFORMS[ctx.params["transform"]]
    ok, why = t.available()
    if not ok:
        raise RuntimeError(why)
    scope = ctx.scope or {}
    again = bool(ctx.params.get("again"))
    work = _sources(scope, t, again)
    steps = []
    for a, todo, d in work:
        if not todo:
            continue  # up to date; nothing to extend
        group = d["label"] if d else _next_label(a["label"], t)
        steps.append((ctx.add_step(f"{t.title}: {a['label']}", total=len(todo), group=group), a, todo, d))
    made, labels, ids = 0, [], []
    for idx, a, todo, d in steps:
        did = _ensure_derived(a, t, d)
        labels.append(q1("SELECT label FROM archives WHERE id=:i", i=did)["label"])  # type: ignore[index]
        ids.append(did)
        ctx.start(idx)
        fails = 0
        for f in todo:
            src = model_input_path(f["sha256"], f["media_kind"]) if t.key == "describe_images" else None
            from rb.workspace.scope import content_path

            src = src or content_path(f["sha256"])
            rel = q1("SELECT rel_path FROM archive_files WHERE archive_id=:a AND sha256=:s ORDER BY id LIMIT 1", a=a["id"], s=f["sha256"])
            if src is None or rel is None:
                fails += 1
                ctx.advance(idx)
                continue
            t0 = time.monotonic()
            try:
                text = t.fn(Path(src), {})
            except Exception as exc:  # noqa: BLE001
                fails += 1
                features.log.warning("transform %s failed on %s: %s", t.key, f["sha256"], exc)
                ctx.advance(idx)
                continue
            features.record_rate(f"tx:{t.key}", time.monotonic() - t0, _units(t, [f]))
            data = text.encode("utf-8")
            sha = hashlib.sha256(data).hexdigest()
            out_rel = rel["rel_path"] + ".txt"
            out = DERIVED_DIR / str(did) / out_rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            x(
                "INSERT INTO files(sha256, sha1, md5, size, ext, media_kind) VALUES (:s, :s1, :m, :z, '.txt', 'text') ON CONFLICT DO NOTHING",
                s=sha, s1=hashlib.sha1(data).hexdigest(), m=hashlib.md5(data).hexdigest(), z=len(data),
            )
            x(
                "INSERT INTO archive_files(archive_id, sha256, rel_path, size) VALUES (:a, :s, :r, :z) ON CONFLICT (archive_id, rel_path) DO UPDATE SET sha256 = EXCLUDED.sha256",
                a=did, s=sha, r=out_rel, z=len(data),
            )
            x(
                "INSERT INTO file_lineage(derived_archive_id, derived_sha256, source_sha256, transform_key, model) VALUES (:d, :ds, :ss, :k, :m) ON CONFLICT DO NOTHING",
                d=did, ds=sha, ss=f["sha256"], k=t.key, m=t.model(),
            )
            made += 1
            ctx.advance(idx)
        x("UPDATE archives SET ingested_at = now() WHERE id = :d", d=did)
        ctx.finish(idx, detail=f"{len(todo) - fails} output(s)" + (f", {fails} failed" if fails else ""))
    msg = f"{t.title} complete — {made} new output(s)" + (f" in {', '.join(labels)}" if labels else "")
    # derived_ids: the archives this run created or extended (Review opens them, read through the new text)
    return {"made": made, "derived": labels, "derived_ids": ids, "transform": t.key, "message": msg}

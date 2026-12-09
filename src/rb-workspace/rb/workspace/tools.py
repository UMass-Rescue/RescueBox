"""Investigate tools. Each runs on a scope after its required features are prepared."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from rb.workspace import features, settings
from rb.workspace.db import jdump, q, vec, xmany
from rb.workspace.jobs import JobContext, handler
from rb.workspace.scope import describe, scope_files

Row = dict[str, Any]  # {sha256, score, signals: {...}, payload: {...}}


@dataclass
class Tool:
    key: str
    title: str
    summary: str
    fields: list[dict]
    requires: Callable[[dict], list[str]]
    run: Callable[[JobContext, int, dict, dict], list[Row]]
    kinds: tuple[str, ...] = ("image",)
    section: str = "investigate"
    extra: dict = field(default_factory=dict)


TOOLS: dict[str, Tool] = {}

SIGNALS = {
    "pdq": ("PDQ", "pdq", "near-duplicate"),
    "semantic": ("Semantic", "semantic", "visually similar"),
    "private": ("Private", "private", "anonymized; needed to match shared hash sets"),
    "essay": ("Essay", "essay_vec", "similar scene"),
    "face": ("Face", "faces", "same person"),
}


def _query_work_copy(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"Query image not found: {p}")
    with Image.open(p) as im:
        im = ImageOps.exif_transpose(im)
        im.draft("RGB", (1600, 1600))
        rgb = im.convert("RGB")
    rgb.thumbnail((1600, 1600))
    out = Path(tempfile.mkdtemp()) / "query.jpg"
    rgb.save(out, "JPEG", quality=92)
    return out


def _cos_rows(table: str, qv: np.ndarray, shas: list[str]) -> dict[str, float]:
    rows = q(
        f"SELECT sha256, 1 - (emb <=> CAST(:v AS vector)) AS s FROM {table} WHERE sha256 = ANY(:s)",
        v=vec(qv), s=shas,
    )
    return {r["sha256"]: float(r["s"]) for r in rows}


# ---------------------------------------------------------------------------
# Image Matching
# ---------------------------------------------------------------------------
def _im_requires(p: dict) -> list[str]:
    return [SIGNALS[s][1] for s in p.get("signals", []) if s in SIGNALS]


def _image_matching(ctx: JobContext, step: int, scope: dict, p: dict) -> list[Row]:
    thr = settings.thresholds()
    signals = [s for s in p.get("signals", []) if s in SIGNALS]
    files = scope_files(scope, ["image"])
    shas = [f["sha256"] for f in files]
    qpath = _query_work_copy(p["query_image"])
    ctx.start(step, total=len(signals) + 1, detail="Hashing the query image")
    passed: dict[str, dict[str, float]] = {}

    def keep(sig: str, sha: str, norm: float) -> None:
        passed.setdefault(sha, {})[sig] = round(norm, 3)

    if "pdq" in signals:
        from rb.workspace.media import pdq_of

        with Image.open(qpath) as im:
            bits, quality = pdq_of(im)
        rows = q(
            # bit_count (Postgres 14+) rather than pgvector's <~>, which needs pgvector 0.7+.
            "SELECT sha256, bit_count(bits # CAST(:b AS bit(256))) AS d, quality FROM fv_pdq WHERE sha256 = ANY(:s)",
            b=bits, s=shas,
        )
        for r in rows:
            if r["quality"] >= thr["pdq_min_quality"] and quality >= thr["pdq_min_quality"] and r["d"] <= thr["pdq_max_distance"]:
                keep("pdq", r["sha256"], 1 - r["d"] / 256)
        ctx.advance(step)
    if "semantic" in signals:
        qv = features.siglip_embed_image(Image.open(qpath).convert("RGB"))
        for sha, s in _cos_rows("fv_semantic", qv, shas).items():
            if s >= thr["semantic_similar"]:
                keep("semantic", sha, s)
        ctx.advance(step)
    if "private" in signals:
        qv = features.private_embed_path(qpath)
        for sha, s in _cos_rows("fv_private", qv, shas).items():
            if s >= thr["private_similar"]:
                keep("private", sha, s)
        ctx.advance(step)
    if "essay" in signals:
        from image_matching.hashing.essay import create_redacted_essay

        essay = create_redacted_essay(str(qpath), model=settings.get("essay_model"))
        qv = features.bge_embed([essay])[0]
        for sha, s in _cos_rows("fv_essay", qv, shas).items():
            if s >= thr["essay_similar"]:
                keep("essay", sha, s)
        ctx.advance(step, detail=f"Query essay: {essay[:120]}…")
    if "face" in signals:
        dets = features.detect_faces([qpath], thr["face_min_confidence"]).get(str(qpath), [])
        best: dict[str, float] = {}
        for d in dets:
            rows = q(
                "SELECT sha256, max(1 - (emb <=> CAST(:v AS vector))) AS s FROM face_detections "
                "WHERE sha256 = ANY(:s) GROUP BY sha256",
                v=vec(d["embedding"]), s=shas,
            )
            for r in rows:
                best[r["sha256"]] = max(best.get(r["sha256"], -1), float(r["s"]))
        for sha, s in best.items():
            if 1 - s <= thr["face_max_distance"]:
                keep("face", sha, s)
        ctx.advance(step, detail=f"{len(dets)} face(s) in the query image")
    rows_out = []
    for sha, sig in passed.items():
        fused = sum(sig.values()) / len(sig)
        rows_out.append({"sha256": sha, "score": round(fused, 3), "signals": sig, "payload": {}})
    rows_out.sort(key=lambda r: (len(r["signals"]), r["score"]), reverse=True)
    return rows_out


TOOLS["image_matching"] = Tool(
    "image_matching",
    "Image Matching",
    "Find images matching a query image.",
    [
        {"key": "query_image", "label": "Query image", "type": "file", "required": True},
        {
            "key": "signals",
            "label": "Match using",
            "type": "multi",
            "options": [{"key": k, "label": f"{v[0]} ({v[2]})"} for k, v in SIGNALS.items()],
            "default": ["pdq", "semantic"],
        },
    ],
    _im_requires,
    _image_matching,
)


# ---------------------------------------------------------------------------
# Search Images (CLIP text → image)
# ---------------------------------------------------------------------------
def _search_images(ctx, step, scope, p):
    files = scope_files(scope, ["image"])
    ctx.start(step, total=1, detail=f"Searching {len(files)} images")
    qv = features.clip_text(p["query"])
    sims = _cos_rows("fv_clip", qv, [f["sha256"] for f in files])
    m = float(p.get("min_similarity") or settings.get("thr.search_images_min"))
    rows = [{"sha256": s, "score": round(v, 3), "signals": {"CLIP": round(v, 3)}, "payload": {}} for s, v in sims.items() if v >= m]
    rows.sort(key=lambda r: r["score"], reverse=True)
    ctx.advance(step)
    return rows[: int(p.get("top_k") or 50)]


TOOLS["search_images"] = Tool(
    "search_images",
    "Search Images",
    "Find images by what they show.",
    [
        {"key": "query", "label": "Describe what you are looking for", "type": "text", "required": True},
        {"key": "top_k", "label": "Maximum results", "type": "number", "default": 50},
        {"key": "min_similarity", "label": "Minimum similarity (blank = Settings)", "type": "number", "default": None},
    ],
    lambda p: ["clip"],
    _search_images,
)


# ---------------------------------------------------------------------------
# Find Face Match
# ---------------------------------------------------------------------------
def _find_face(ctx, step, scope, p):
    thr = settings.thresholds()
    files = scope_files(scope, ["image"])
    qpath = _query_work_copy(p["query_image"])
    ctx.start(step, total=1, detail="Detecting faces in the query image")
    dets = features.detect_faces([qpath], thr["face_min_confidence"]).get(str(qpath), [])
    best: dict[str, tuple[float, int]] = {}
    for d in dets:
        rows = q(
            "SELECT DISTINCT ON (sha256) sha256, idx, 1 - (emb <=> CAST(:v AS vector)) AS s FROM face_detections "
            "WHERE sha256 = ANY(:s) ORDER BY sha256, emb <=> CAST(:v AS vector)",
            v=vec(d["embedding"]), s=[f["sha256"] for f in files],
        )
        for r in rows:
            if r["s"] > best.get(r["sha256"], (-1, 0))[0]:
                best[r["sha256"]] = (float(r["s"]), r["idx"])
    ctx.advance(step, detail=f"{len(dets)} face(s) in the query image")
    rows = [
        {"sha256": s, "score": round(v, 3), "signals": {"Face": round(v, 3)}, "payload": {"face_idx": i}}
        for s, (v, i) in best.items()
        if 1 - v <= thr["face_max_distance"]
    ]
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows


TOOLS["find_face"] = Tool(
    "find_face",
    "Find Face Match",
    "Find a person across data archives.",
    [{"key": "query_image", "label": "Photo of the person", "type": "file", "required": True}],
    lambda p: ["faces"],
    _find_face,
)


# ---------------------------------------------------------------------------
# Search Text
# ---------------------------------------------------------------------------
def _search_text(ctx, step, scope, p):
    files = scope_files(scope, ["text"])
    ctx.start(step, total=1, detail=f"Searching {len(files)} text files")
    qv = features.bge_embed([p["query"]])[0]
    rows = q(
        "SELECT DISTINCT ON (sha256) sha256, idx, text, 1 - (emb <=> CAST(:v AS vector)) AS s FROM text_chunks "
        "WHERE sha256 = ANY(:s) ORDER BY sha256, emb <=> CAST(:v AS vector)",
        v=vec(qv), s=[f["sha256"] for f in files],
    )
    m = float(p.get("min_similarity") or settings.get("thr.search_text_min"))
    out = [
        {"sha256": r["sha256"], "score": round(float(r["s"]), 3), "signals": {"Text": round(float(r["s"]), 3)},
         "payload": {"snippet": r["text"][:300]}}
        for r in rows if r["s"] >= m
    ]
    out.sort(key=lambda r: r["score"], reverse=True)
    ctx.advance(step)
    return out[: int(p.get("top_k") or 50)]


TOOLS["search_text"] = Tool(
    "search_text",
    "Search Text",
    "Search transcripts, document text and image descriptions.",
    [
        {"key": "query", "label": "What are you looking for?", "type": "text", "required": True},
        {"key": "top_k", "label": "Maximum results", "type": "number", "default": 50},
        {"key": "min_similarity", "label": "Minimum similarity (blank = Settings)", "type": "number", "default": None},
    ],
    lambda p: ["text_chunks"],
    _search_text,
    kinds=("text",),
    extra={"hint": "Run a Transform first (Transcribe Audio, Describe Images, Extract Document Text) to create text to search."},
)


# ---------------------------------------------------------------------------
# Detect Deepfakes
# ---------------------------------------------------------------------------
def _deepfakes(ctx, step, scope, p):
    files = scope_files(scope, ["image"])
    ctx.start(step, total=1)
    rows = q(
        "SELECT sha256, payload FROM file_features WHERE feature='deepfake' AND status='done' AND sha256 = ANY(:s)",
        s=[f["sha256"] for f in files],
    )
    only_flagged = p.get("show", "flagged") == "flagged"
    out = []
    for r in rows:
        pr = r["payload"]
        if only_flagged and pr["prediction"] not in ("likely fake", "uncertain"):
            continue
        fake = 1 - pr["real_confidence"]
        out.append({"sha256": r["sha256"], "score": round(fake, 3), "signals": {pr["prediction"]: round(fake, 3)}, "payload": pr})
    out.sort(key=lambda r: r["score"], reverse=True)
    ctx.advance(step)
    return out


TOOLS["deepfakes"] = Tool(
    "deepfakes",
    "Detect Deepfakes",
    "Flag likely manipulated images.",
    [
        {
            "key": "show", "label": "Show", "type": "select", "default": "flagged",
            "options": [{"key": "flagged", "label": "Likely fake + uncertain"}, {"key": "all", "label": "All images, most suspicious first"}],
        }
    ],
    lambda p: ["deepfake"],
    _deepfakes,
)


# ---------------------------------------------------------------------------
# Age & Gender
# ---------------------------------------------------------------------------
AGE_BUCKETS = ["(0-2)", "(4-6)", "(8-12)", "(15-20)", "(25-32)", "(38-43)", "(48-53)", "(60-100)"]


def _age_gender(ctx, step, scope, p):
    files = scope_files(scope, ["image"])
    ctx.start(step, total=1)
    rows = q(
        "SELECT sha256, payload FROM file_features WHERE feature='agegender' AND status='done' AND sha256 = ANY(:s)",
        s=[f["sha256"] for f in files],
    )
    ages = set(p.get("ages") or AGE_BUCKETS)
    gender = p.get("gender", "any")
    out = []
    for r in rows:
        faces = [f for f in r["payload"]["faces"] if f["age"] in ages and (gender == "any" or f["gender"] == gender)]
        if faces:
            sig = {f"{f['gender']} {f['age'].strip('()')}": 1.0 for f in faces[:4]}
            out.append({"sha256": r["sha256"], "score": float(len(faces)), "signals": sig, "payload": {"faces": faces}})
    out.sort(key=lambda r: r["score"], reverse=True)
    ctx.advance(step)
    return out


TOOLS["age_gender"] = Tool(
    "age_gender",
    "Age & Gender",
    "Estimate the age and gender of detected faces.",
    [
        {"key": "ages", "label": "Age ranges", "type": "multi", "options": [{"key": a, "label": a} for a in AGE_BUCKETS], "default": AGE_BUCKETS},
        {
            "key": "gender", "label": "Gender", "type": "select", "default": "any",
            "options": [{"key": "any", "label": "Any"}, {"key": "Female", "label": "Female"}, {"key": "Male", "label": "Male"}],
        },
    ],
    lambda p: ["agegender"],
    _age_gender,
)


# ---------------------------------------------------------------------------
# Job handler
# ---------------------------------------------------------------------------
@handler("tool")
def run_tool(ctx: JobContext) -> dict:
    tool = TOOLS[ctx.params["tool"]]
    params = ctx.params.get("params") or {}
    scope = ctx.scope or {}
    plan = features.plan(tool.requires(params), scope)
    features.run_prepare(ctx, plan, scope)
    step = ctx.add_step(tool.title, group=tool.title)
    rows = tool.run(ctx, step, scope, params)
    xmany(
        "INSERT INTO job_results(job_id, rank, sha256, score, signals, payload) VALUES (:j, :r, :s, :sc, CAST(:sg AS jsonb), CAST(:p AS jsonb))",
        [
            {"j": ctx.id, "r": i, "s": r["sha256"], "sc": r["score"], "sg": jdump(r["signals"]), "p": jdump(r["payload"])}
            for i, r in enumerate(rows)
        ],
    )
    n_archives = len({f["archive_id"] for f in scope_files(scope) if f["sha256"] in {r["sha256"] for r in rows}})
    noun = "match" if tool.key in ("image_matching", "find_face", "search_text", "search_images") else "result"
    msg = f"{tool.title} complete — {len(rows)} {noun}{'es' if noun == 'match' and len(rows) != 1 else ('s' if len(rows) != 1 and noun != 'match' else '')} across {n_archives} data archive(s) in {describe(scope)}"
    ctx.finish(step, detail=f"{len(rows)} result(s)")
    return {"n_results": len(rows), "n_archives": n_archives, "message": msg}

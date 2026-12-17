"""Feature registry + ledger + planner + time estimates.

Each feature is computed once per file content (sha256) and recorded in ``file_features``
as done / empty / failed. Tools, filters and transforms declare which features they need;
the planner counts what is missing per archive and estimates how long it will take.

Adapters below are the only place that imports plugin code (lazily).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from rb.workspace import settings
from rb.workspace.db import jdump, q, vec, x, xmany
from rb.workspace.scope import model_input_path, scope_archives, scope_files

log = logging.getLogger("rb.workspace.features")

Result = dict[str, tuple[str, Any]]  # sha -> (status, payload)


@dataclass
class FeatureSpec:
    key: str
    label: str
    kinds: tuple[str, ...]
    default_s: float  # seconds per file on reference hardware (M4, CPU)
    load_s: float  # one-time model load
    compute: Callable[[list[tuple[str, Path]]], Result]
    deps: tuple[str, ...] = ()
    batch: int = 4
    model: str = ""
    available: Callable[[], tuple[bool, str]] = field(default=lambda: (True, ""))


FEATURES: dict[str, FeatureSpec] = {}
_loaded: set[str] = set()
_model_lock = threading.Lock()


def register(spec: FeatureSpec) -> None:
    FEATURES[spec.key] = spec


# ---------------------------------------------------------------------------
# Model singletons (lazy)
# ---------------------------------------------------------------------------
_cache: dict[str, Any] = {}


def _siglip():
    if "siglip" not in _cache:
        import image_similarity.main as ism

        _cache["siglip"] = (ism, *ism._get_onnx_vision_model())
    return _cache["siglip"]


def siglip_embed_paths(paths: list[Path]) -> dict[str, np.ndarray]:
    ism, sess, proc = _siglip()
    out, _ = ism._embed_images_batch(sess, proc, [str(p) for p in paths], batch_size=8)
    return out


def siglip_embed_image(img) -> np.ndarray:
    ism, sess, proc = _siglip()
    return ism._embed_pil_image(sess, proc, img)


def private_embed_path(path: Path) -> np.ndarray:
    from PIL import Image
    from image_similarity.anonymizer import anonymize_image

    with Image.open(path) as im:
        anon = anonymize_image(im.convert("RGB"))
    return siglip_embed_image(anon)


def _bge():
    if "bge" not in _cache:
        from sentence_transformers import SentenceTransformer

        _cache["bge"] = SentenceTransformer("BAAI/bge-m3")
    return _cache["bge"]


def bge_embed(texts: list[str]) -> np.ndarray:
    return np.asarray(_bge().encode(texts, normalize_embeddings=True, batch_size=8), dtype=np.float32)


def _faces_fn():
    if "faces" not in _cache:
        import face_detection_recognition
        from rb.lib.ml_service import register_plugin_onnx_models

        register_plugin_onnx_models(
            "face_detection_recognition", Path(face_detection_recognition.__file__).parent
        )
        from face_detection_recognition.face_representation import detect_faces_and_get_embeddings

        _cache["faces"] = detect_faces_and_get_embeddings
    return _cache["faces"]


def detect_faces(paths: list[Path], min_conf: float) -> dict[str, list[dict]]:
    """Facenet512 embeddings of RetinaFace detections, keyed by input path."""
    fn = _faces_fn()
    ok, out = fn(
        [str(p) for p in paths],
        model_name="Facenet512",
        detector_backend="retinaface",
        separate_detections=True,
    )
    res: dict[str, list[dict]] = {str(p): [] for p in paths}
    if not ok and out:  # (False, [error]); (False, []) only means that no picture has a face
        raise RuntimeError(f"face detection failed: {out[0]}")
    for per_image in out:
        for det in per_image or []:
            if float(det.get("confidence", 0)) >= min_conf:
                res.setdefault(det["image_path"], []).append(det)
    return res


def _clip():
    if "clip" not in _cache:
        import image_embeddings.main as iem

        proc = iem._get_clip_processor()
        sessions = iem._get_onnx_sessions()
        _cache["clip"] = (iem, proc, sessions, iem._dummy_text_inputs(proc), iem._dummy_pixel_values(proc))
    return _cache["clip"]


def clip_image(path: Path) -> np.ndarray:
    from PIL import Image

    iem, proc, sessions, dummy_text, _ = _clip()
    with Image.open(path) as im:
        inputs = {**dict(proc(images=im.convert("RGB"), return_tensors="np", do_rescale=True)), **dummy_text}
    sess, req = iem._pick_session_for_inputs(sessions, inputs, "vision")
    e = sess.run(["image_embeds"], {k: v for k, v in inputs.items() if k in req})[0]
    e = e / np.linalg.norm(e, axis=-1, keepdims=True)
    return e.squeeze()


def clip_text(query: str) -> np.ndarray:
    iem, proc, sessions, _, dummy_px = _clip()
    inputs = {**dict(proc(text=[query], return_tensors="np", padding=True)), "pixel_values": dummy_px}
    sess, req = iem._pick_session_for_inputs(sessions, inputs, "text")
    e = sess.run(["text_embeds"], {k: v for k, v in inputs.items() if k in req})[0]
    e = e / np.linalg.norm(e, axis=-1, keepdims=True)
    return e.squeeze()


def _deepfake():
    if "deepfake" not in _cache:
        import deepfake_detection.main as dfm
        from deepfake_detection.process.bnext_M import BNext_M_ModelONNX

        m = BNext_M_ModelONNX()
        from rb.workspace.config import TMP_DIR

        m.crop_preview_dir = str(TMP_DIR)  # type: ignore[attr-defined]
        try:
            fc = dfm._load_face_detector_session()
        except Exception:  # noqa: BLE001
            fc = None
        _cache["deepfake"] = (m, fc)
    return _cache["deepfake"]


def _agegender():
    if "agegender" not in _cache:
        from age_and_gender_detection.main import model

        _cache["agegender"] = model
    return _cache["agegender"]


def _ollama_has(model: str) -> tuple[bool, str]:
    try:
        import ollama

        names = {m.model for m in ollama.list()["models"]}
        return (model in names, "" if model in names else f"Ollama model {model} is not installed")
    except Exception as exc:  # noqa: BLE001
        return False, f"Ollama is not reachable ({exc.__class__.__name__})"


def _hf_cached(repo: str) -> tuple[bool, str]:
    p = Path.home() / ".cache" / "huggingface" / "hub" / ("models--" + repo.replace("/", "--"))
    return (p.is_dir(), "" if p.is_dir() else f"model {repo} is not downloaded")


# ---------------------------------------------------------------------------
# Compute functions: each returns {sha: (status, payload)} and stores vectors.
# ---------------------------------------------------------------------------
def _compute_pdq(items):
    from PIL import Image

    from rb.workspace.media import pdq_of

    res: Result = {}
    rows = []
    for sha, p in items:
        with Image.open(p) as im:
            bits, quality = pdq_of(im)
        rows.append({"s": sha, "b": bits, "q": quality})
        res[sha] = ("done", {"quality": quality})
    xmany(
        "INSERT INTO fv_pdq(sha256, bits, quality) VALUES (:s, CAST(:b AS bit(256)), :q) "
        "ON CONFLICT (sha256) DO UPDATE SET bits=EXCLUDED.bits, quality=EXCLUDED.quality",
        rows,
    )
    return res


def _store_vectors(table: str, pairs: list[tuple[str, np.ndarray]]) -> None:
    xmany(
        f"INSERT INTO {table}(sha256, emb) VALUES (:s, CAST(:e AS vector)) "
        "ON CONFLICT (sha256) DO UPDATE SET emb = EXCLUDED.emb",
        [{"s": s, "e": vec(v)} for s, v in pairs],
    )


def _compute_semantic(items):
    embs = siglip_embed_paths([p for _, p in items])
    pairs = [(sha, embs[str(p)]) for sha, p in items if str(p) in embs]
    _store_vectors("fv_semantic", pairs)
    done = {s for s, _ in pairs}
    return {sha: (("done", None) if sha in done else ("failed", "could not decode")) for sha, _ in items}


def _compute_private(items):
    pairs = [(sha, private_embed_path(p)) for sha, p in items]
    _store_vectors("fv_private", pairs)
    return {sha: ("done", None) for sha, _ in items}


def _compute_essay(items):
    from image_matching.hashing.essay import create_redacted_essay

    model = settings.get("essay_model")
    return {sha: ("done", {"essay": create_redacted_essay(str(p), model=model)}) for sha, p in items}


def _compute_essay_vec(items):
    shas = [s for s, _ in items]
    rows = q(
        "SELECT sha256, payload->>'essay' AS essay FROM file_features WHERE feature='essay' AND sha256 = ANY(:s)",
        s=shas,
    )
    essays = {r["sha256"]: r["essay"] for r in rows if r["essay"]}
    res: Result = {s: ("empty", None) for s in shas}
    if essays:
        keys = list(essays)
        embs = bge_embed([essays[k] for k in keys])
        _store_vectors("fv_essay", list(zip(keys, embs)))
        for k in keys:
            res[k] = ("done", None)
    return res


def _compute_faces(items):
    min_conf = float(settings.get("thr.face_min_confidence"))
    dets = detect_faces([p for _, p in items], min_conf)
    res: Result = {}
    rows = []
    for sha, p in items:
        found = dets.get(str(p), [])
        for i, d in enumerate(found):
            rows.append(
                {"s": sha, "i": i, "b": jdump([float(v) for v in d["bbox"]]), "c": float(d["confidence"]), "e": vec(d["embedding"])}
            )
        res[sha] = ("done" if found else "empty", {"count": len(found)})
    xmany("DELETE FROM face_detections WHERE sha256 = :s", [{"s": s} for s, _ in items])
    xmany(
        "INSERT INTO face_detections(sha256, idx, bbox, conf, emb) VALUES (:s, :i, CAST(:b AS jsonb), :c, CAST(:e AS vector))",
        rows,
    )
    return res


def _compute_clip(items):
    pairs = [(sha, clip_image(p)) for sha, p in items]
    _store_vectors("fv_clip", pairs)
    return {sha: ("done", None) for sha, _ in items}


def _compute_deepfake(items):
    from PIL import Image

    m, fc = _deepfake()
    res: Result = {}
    for sha, p in items:
        with Image.open(p) as im:
            pr = m.postprocess(m.predict(m.preprocess(im.convert("RGB"), facecrop=fc)))
        res[sha] = ("done", {"prediction": pr["prediction"], "real_confidence": float(pr["confidence"])})
    return res


def _compute_agegender(items):
    model = _agegender()
    res: Result = {}
    for sha, p in items:
        preds = model.predict_age_and_gender(str(p))
        res[sha] = ("done" if preds else "empty", {"faces": preds})
    return res


def _chunks(text: str, size: int = 900, overlap: int = 150) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    out, i = [], 0
    while i < len(text):
        out.append(text[i : i + size])
        i += size - overlap
    return out


def _compute_text_chunks(items):
    res: Result = {}
    rows = []
    for sha, p in items:
        try:
            txt = Path(p).read_text(encoding="utf-8", errors="ignore")[:2_000_000]
        except OSError as exc:
            res[sha] = ("failed", str(exc))
            continue
        chunks = _chunks(txt)
        if not chunks:
            res[sha] = ("empty", None)
            continue
        embs = bge_embed(chunks)
        for i, (c, e) in enumerate(zip(chunks, embs)):
            rows.append({"s": sha, "i": i, "t": c, "e": vec(e)})
        res[sha] = ("done", {"chunks": len(chunks)})
    xmany("DELETE FROM text_chunks WHERE sha256 = :s", [{"s": s} for s, _ in items])
    xmany("INSERT INTO text_chunks(sha256, idx, text, emb) VALUES (:s, :i, :t, CAST(:e AS vector))", rows)
    return res


PII_ENTITIES = ["PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS"]
PII_MAX_CHARS = 100_000  # the reader shows at most this much text, so spans beyond it would never be seen
PII_MIN_SCORE = 0.5


def _pii_available() -> tuple[bool, str]:
    import importlib.util

    ok = importlib.util.find_spec("presidio_analyzer") is not None and importlib.util.find_spec("en_core_web_lg") is not None
    return ok, "" if ok else "Presidio or the spaCy model en_core_web_lg is not installed"


def _compute_pii(items):
    """Personal identifiers in text files (Presidio, the engine essay redaction uses): counts and character spans."""
    from image_matching.hashing.privacy import _engines

    analyzer = _engines()[0]
    res: Result = {}
    for sha, p in items:
        try:
            txt = Path(p).read_text(encoding="utf-8", errors="ignore")[:PII_MAX_CHARS]
        except OSError as exc:
            res[sha] = ("failed", str(exc))
            continue
        found = [r for r in analyzer.analyze(text=txt, entities=PII_ENTITIES, language="en") if r.score >= PII_MIN_SCORE]
        if not found:
            res[sha] = ("empty", None)
            continue
        counts: dict[str, int] = {}
        for r in found:
            counts[r.entity_type] = counts.get(r.entity_type, 0) + 1
        res[sha] = ("done", {"counts": counts, "spans": sorted([r.start, r.end, r.entity_type] for r in found)[:500]})
    return res


register(FeatureSpec("pdq", "PDQ hash", ("image",), 0.15, 0.0, _compute_pdq, batch=16, model="pdq"))
register(FeatureSpec("semantic", "Semantic hash", ("image",), 1.6, 8.0, _compute_semantic, batch=8, model="siglip2-so400m"))
register(FeatureSpec("private", "Private semantic hash", ("image",), 7.0, 12.0, _compute_private, batch=2, model="clipseg+siglip2"))
register(
    FeatureSpec(
        "essay", "Essay hash", ("image",), 7.0, 6.0, _compute_essay, batch=1, model="qwen3-vl:4b",
        available=lambda: _ollama_has(settings.get("essay_model")),
    )
)
register(
    FeatureSpec(
        "essay_vec", "Essay embeddings", ("image",), 0.2, 12.0, _compute_essay_vec, deps=("essay",), batch=16,
        model="bge-m3", available=lambda: _hf_cached("BAAI/bge-m3"),
    )
)
register(FeatureSpec("faces", "Face embeddings", ("image",), 1.9, 3.0, _compute_faces, batch=4, model="retinaface+facenet512"))
register(FeatureSpec("clip", "CLIP image embeddings", ("image",), 0.4, 3.0, _compute_clip, batch=8, model="clip-vit-b32"))
register(FeatureSpec("deepfake", "Deepfake scores", ("image",), 1.2, 4.0, _compute_deepfake, batch=4, model="bnext-m"))
register(FeatureSpec("agegender", "Age & gender estimates", ("image",), 0.6, 1.0, _compute_agegender, batch=8, model="googlenet"))
register(
    FeatureSpec(
        "text_chunks", "Text embeddings", ("text",), 0.6, 12.0, _compute_text_chunks, batch=8,
        model="bge-m3", available=lambda: _hf_cached("BAAI/bge-m3"),
    )
)
register(
    FeatureSpec(
        "pii", "Personal identifiers", ("text",), 0.2, 6.0, _compute_pii, batch=8,
        model="presidio+en_core_web_lg", available=_pii_available,
    )
)
FEATURE_ORDER = list(FEATURES)


# ---------------------------------------------------------------------------
# Stats (time estimates)
# ---------------------------------------------------------------------------
def per_file_s(key: str) -> tuple[float, bool]:
    """(seconds per file, measured on this machine?)"""
    rows = q("SELECT ewma_s, samples FROM feature_stats WHERE feature = :f", f=key)
    if rows and rows[0]["samples"] > 0:
        return float(rows[0]["ewma_s"]), True
    return FEATURES[key].default_s, False


def record_rate(key: str, seconds: float, n: int) -> None:
    if n <= 0:
        return
    rate = seconds / n
    x(
        "INSERT INTO feature_stats(feature, ewma_s, samples) VALUES (:f, :r, 1) "
        "ON CONFLICT (feature) DO UPDATE SET ewma_s = CASE WHEN feature_stats.samples = 0 THEN :r "
        "ELSE 0.7 * feature_stats.ewma_s + 0.3 * :r END, samples = feature_stats.samples + 1",
        f=key, r=rate,
    )


def load_cost(key: str) -> float:
    return 0.0 if key in _loaded else FEATURES[key].load_s


# ---------------------------------------------------------------------------
# Ledger + compute
# ---------------------------------------------------------------------------
def expand(required: list[str]) -> list[str]:
    need: set[str] = set()

    def add(k: str) -> None:
        if k in need:
            return
        for d in FEATURES[k].deps:
            add(d)
        need.add(k)

    for k in required:
        add(k)
    return [k for k in FEATURE_ORDER if k in need]


def ledger(shas: list[str], keys: list[str]) -> set[tuple[str, str]]:
    if not shas or not keys:
        return set()
    rows = q(
        "SELECT sha256, feature FROM file_features WHERE sha256 = ANY(:s) AND feature = ANY(:k) AND status <> 'failed'",
        s=shas, k=keys,
    )
    return {(r["sha256"], r["feature"]) for r in rows}


def compute(key: str, files: list[dict], on_progress: Callable[[int], None] | None = None) -> dict[str, int]:
    """Compute ``key`` for files (dicts with sha256, media_kind) that lack it. Returns status counts."""
    spec = FEATURES[key]
    have = ledger([f["sha256"] for f in files], [key])
    todo = [f for f in files if (f["sha256"], key) not in have and f["media_kind"] in spec.kinds]
    counts = {"done": 0, "empty": 0, "failed": 0}
    with _model_lock:
        for i in range(0, len(todo), spec.batch):
            batch = todo[i : i + spec.batch]
            items, missing_input = [], []
            for f in batch:
                p = model_input_path(f["sha256"], f["media_kind"])
                (items if p else missing_input).append((f["sha256"], p))
            t0 = time.monotonic()
            try:
                res = spec.compute(items) if items else {}
            except Exception as exc:  # noqa: BLE001  (per-batch failure → per-file retry)
                log.warning("feature %s batch failed (%s); retrying per file", key, exc)
                res = {}
                for it in items:
                    try:
                        res.update(spec.compute([it]))
                    except Exception as exc2:  # noqa: BLE001
                        res[it[0]] = ("failed", str(exc2)[:500])
            dt = time.monotonic() - t0
            if items:
                eff = dt
                if key not in _loaded:  # first batch includes the model load
                    eff = max(dt - spec.load_s, dt * 0.3)
                    _loaded.add(key)
                record_rate(key, eff, len(items))
            for sha, _ in missing_input:
                res[sha] = ("failed", "content not available")
            rows = []
            for sha, (status, payload) in res.items():
                counts[status] = counts.get(status, 0) + 1
                rows.append(
                    {
                        "s": sha, "f": key, "st": status,
                        "p": jdump(payload) if status != "failed" else None,
                        "e": payload if status == "failed" else None,
                        "d": int(dt * 1000 / max(1, len(items))),
                    }
                )
            xmany(
                "INSERT INTO file_features(sha256, feature, status, payload, error, duration_ms) "
                "VALUES (:s, :f, :st, CAST(:p AS jsonb), :e, :d) ON CONFLICT (sha256, feature) DO UPDATE SET "
                "status=EXCLUDED.status, payload=EXCLUDED.payload, error=EXCLUDED.error, duration_ms=EXCLUDED.duration_ms, computed_at=now()",
                rows,
            )
            if on_progress:
                on_progress(len(batch))
    return counts


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------
def plan(required: list[str], scope: dict) -> dict:
    keys = expand(required)
    archives = scope_archives(scope)
    files = scope_files(scope)
    have = ledger([f["sha256"] for f in files], keys)
    groups = []
    rough = False
    total = 0.0
    loads: set[str] = set()
    unavailable = []
    for k in keys:
        ok, why = FEATURES[k].available()
        if not ok:
            unavailable.append({"feature": k, "label": FEATURES[k].label, "reason": why})
    bad = {u["feature"] for u in unavailable}
    for a in archives:
        afiles = [f for f in files if f["archive_id"] == a["id"]]
        steps, ready = [], []
        for k in keys:
            spec = FEATURES[k]
            applicable = [f for f in afiles if f["media_kind"] in spec.kinds]
            if not applicable:
                continue
            missing = [f for f in applicable if (f["sha256"], k) not in have]
            if missing and k not in bad:
                s, measured = per_file_s(k)
                rough = rough or not measured
                eta = len(missing) * s
                if k not in loads:
                    eta += load_cost(k)
                    loads.add(k)
                total += eta
                steps.append({"feature": k, "label": spec.label, "missing": len(missing), "eta_s": round(eta, 1)})
            elif not missing:
                ready.append({"feature": k, "label": spec.label, "n": len(applicable)})
        groups.append(
            {"archive": {"id": a["id"], "label": a["label"], "kind": a["kind"]}, "n_files": len(afiles), "steps": steps, "ready": ready}
        )
    return {
        "features": keys,
        "groups": groups,
        "unavailable": unavailable,
        "prep_eta_s": round(total, 1),
        "rough": rough,
        "n_files": len(files),
        "needs_prep": any(g["steps"] for g in groups),
    }


def run_prepare(ctx, plan_: dict, scope: dict) -> None:
    """Add one step per (archive, missing feature) and compute them, grouped by archive."""
    files = scope_files(scope)
    step_ids = []
    for g in plan_["groups"]:
        for s in g["steps"]:
            idx = ctx.add_step(
                f"{s['label']}", total=s["missing"], group=f"Preparing {g['archive']['label']}", eta_s=s["eta_s"]
            )
            step_ids.append((idx, g["archive"]["id"], s["feature"]))
    for idx, archive_id, key in step_ids:
        afiles = [f for f in files if f["archive_id"] == archive_id]
        ctx.start(idx)
        counts = compute(key, afiles, on_progress=lambda n, i=idx: ctx.advance(i, n))
        detail = ", ".join(f"{v} {k}" for k, v in counts.items() if v)
        ctx.finish(idx, detail=detail or None)

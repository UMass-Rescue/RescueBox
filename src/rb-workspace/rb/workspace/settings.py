"""Workspace settings with reset-to-default."""

from __future__ import annotations

from typing import Any

from rb.workspace.config import EXPORT_DIR
from rb.workspace.db import jdump, q, x

# key -> (default, label, group, help)
DEFAULTS: dict[str, tuple[Any, str, str, str]] = {
    "reviewer_name": ("", "Reviewer name", "General", "Stamped on verdicts."),
    "blur_default": (True, "Blur + greyscale thumbnails by default", "General", "Exposure control."),
    "blur_text_default": (False, "Blur text in text review by default", "General", "Exposure control for disturbing chats or documents."),
    "break_minutes": (45, "Suggest a break after this many minutes of reviewing (0 = never)", "General", "Guided workflows and Review."),
    "export_dir": (str(EXPORT_DIR), "Default export folder", "Storage", ""),
    "import_defaults": (
        {"md5": True, "pdq": True, "semantic": True, "private": False, "essay": False},
        "Pre-processing switched on by default",
        "Import",
        "",
    ),
    "describe_model": ("moondream:latest", "Ollama vision model for Describe Images", "Models", ""),
    "summary_model": ("gemma3:1b", "Ollama model for Summarize Documents", "Models", ""),
    "essay_model": ("qwen3-vl:4b-instruct", "Ollama vision model for essay hashes", "Models", ""),
    # Thresholds
    "thr.pdq_max_distance": (31, "PDQ: match if Hamming distance ≤", "Thresholds", "Out of 256 bits (Meta's guidance)."),
    "thr.pdq_min_quality": (50, "PDQ: ignore hashes with quality <", "Thresholds", ""),
    "thr.semantic_similar": (0.70, "Semantic hash: similar if cosine ≥", "Thresholds", "SigLIP2. Calibrated on the demo set: same series ≥ 0.79, other people ≤ 0.61."),
    "thr.semantic_duplicate": (0.95, "Semantic hash: duplicate if cosine ≥", "Thresholds", "Used by dedup filters and stacks."),
    "thr.private_similar": (0.70, "Private semantic hash: similar if cosine ≥", "Thresholds", ""),
    "thr.essay_similar": (0.80, "Essay hash: similar scene if cosine ≥", "Thresholds", "BGE-M3 embeddings of the essays."),
    "thr.face_max_distance": (0.45, "Face: same person if cosine distance ≤", "Thresholds", "Facenet512 (similarity ≥ 0.55)."),
    "thr.face_min_confidence": (0.70, "Face: ignore detections with confidence <", "Thresholds", ""),
    "thr.search_images_min": (0.20, "Search Images: minimum CLIP similarity", "Thresholds", ""),
    "thr.search_text_min": (0.55, "Search Text: minimum similarity", "Thresholds", "BGE-M3; unrelated texts score ~0.45–0.5."),
    "vics.map": (
        {"1": 1, "2": 0, "3": 0},
        "VICS category for verdicts 1 / 2 / 3",
        "Export",
        "Agency decision. VICS 0 = uncategorised, 1 = CSAM, 2 = child exploitative, 3 = CGI/animation, 4 = comparison.",
    ),
}


def get(key: str) -> Any:
    rows = q("SELECT value FROM settings WHERE key = :k", k=key)
    return rows[0]["value"] if rows else DEFAULTS[key][0]


def get_all() -> list[dict[str, Any]]:
    stored = {r["key"]: r["value"] for r in q("SELECT key, value FROM settings")}
    out = []
    for key, (default, label, group, help_) in DEFAULTS.items():
        out.append(
            {
                "key": key,
                "value": stored.get(key, default),
                "default": default,
                "label": label,
                "group": group,
                "help": help_,
                "is_default": key not in stored,
            }
        )
    return out


def put(key: str, value: Any) -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    x(
        "INSERT INTO settings(key, value) VALUES (:k, CAST(:v AS jsonb)) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        k=key,
        v=jdump(value),
    )


def reset(key: str) -> None:
    x("DELETE FROM settings WHERE key = :k", k=key)


def thresholds() -> dict[str, Any]:
    return {k[4:]: get(k) for k in DEFAULTS if k.startswith("thr.")}

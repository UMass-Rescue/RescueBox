"""Paths and connection settings for the workspace spike."""

from __future__ import annotations

import os
from pathlib import Path

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg2://rbuser:rescue@127.0.0.1:5433/rescuebox_spike",
)

DATA_DIR = Path(
    os.environ.get("RESCUEBOX_SPIKE_DATA", str(Path.home() / ".rescuebox" / "spike"))
).expanduser()
THUMB_DIR = DATA_DIR / "thumbs"  # 320 px previews
WORK_DIR = DATA_DIR / "work"  # 1600 px working copies that every model reads
CACHE_DIR = DATA_DIR / "cache"  # members extracted from UFDRs
DERIVED_DIR = DATA_DIR / "derived"  # Transform outputs
EXPORT_DIR = DATA_DIR / "exports"  # default export folder
TMP_DIR = DATA_DIR / "tmp"

MANAGED_ROOTS = (THUMB_DIR, WORK_DIR, CACHE_DIR, DERIVED_DIR, TMP_DIR)

THUMB_PX = 320
WORK_PX = 1600

for _d in (DATA_DIR, *MANAGED_ROOTS, EXPORT_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def shard(root: Path, sha: str, ext: str) -> Path:
    return root / sha[:2] / f"{sha}{ext}"


def thumb_path(sha: str) -> Path:
    return shard(THUMB_DIR, sha, ".jpg")


def work_path(sha: str) -> Path:
    return shard(WORK_DIR, sha, ".jpg")


def managed_path(path: str | Path) -> Path:
    """Return ``path`` only if it lies inside a RescueBox-managed root.

    Every filesystem delete goes through here, so evidence folders and UFDRs can
    never be removed by RescueBox.
    """
    p = Path(path).resolve()
    for root in MANAGED_ROOTS:
        r = root.resolve()
        if p == r or r in p.parents:
            return p
    raise PermissionError(f"Refusing to touch a path outside RescueBox-managed storage: {p}")

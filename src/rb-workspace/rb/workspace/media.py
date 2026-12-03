"""Media classification, digests and the one-decode thumbnail/working-copy/PDQ step."""

from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path
from typing import BinaryIO

import numpy as np
from PIL import Image, ImageOps

from rb.workspace.config import THUMB_PX, WORK_PX, thumb_path, work_path

Image.MAX_IMAGE_PIXELS = None  # evidence photos can be very large

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff", ".webp", ".heic"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".opus"}
VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
DOC_EXT = {".pdf", ".docx", ".doc", ".rtf", ".odt"}
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".log"}
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}

MEDIA_KINDS = ["image", "audio", "video", "document", "text", "other"]


def media_kind(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in VIDEO_EXT:
        return "video"
    if ext in DOC_EXT:
        return "document"
    if ext in TEXT_EXT:
        return "text"
    mt, _ = mimetypes.guess_type(name)
    if mt:
        for k in ("image", "audio", "video", "text"):
            if mt.startswith(k + "/"):
                return k
    return "other"


def digests(stream: BinaryIO) -> tuple[str, str, str, int]:
    """SHA-256, SHA-1 and MD5 in a single read pass."""
    s256, s1, m5 = hashlib.sha256(), hashlib.sha1(), hashlib.md5()
    size = 0
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        s256.update(chunk)
        s1.update(chunk)
        m5.update(chunk)
        size += len(chunk)
    return s256.hexdigest(), s1.hexdigest(), m5.hexdigest(), size


def pdq_of(img: Image.Image) -> tuple[str, int]:
    import pdqhash

    vec, quality = pdqhash.compute(np.asarray(img.convert("RGB"), dtype=np.uint8))
    bits = "".join("1" if b else "0" for b in vec)
    return bits, int(quality)


def image_derivatives(sha: str, src: str | Path, want_pdq: bool) -> dict:
    """Decode once: write thumbnail + working copy, optionally PDQ (computed on the working copy)."""
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        width, height = im.size
        im.draft("RGB", (WORK_PX, WORK_PX))  # fast JPEG downscale on decode
        rgb = im.convert("RGB")
    rgb.thumbnail((WORK_PX, WORK_PX), Image.Resampling.LANCZOS)
    wp = work_path(sha)
    wp.parent.mkdir(parents=True, exist_ok=True)
    rgb.save(wp, "JPEG", quality=90)
    th = rgb.copy()
    th.thumbnail((THUMB_PX, THUMB_PX), Image.Resampling.LANCZOS)
    tp = thumb_path(sha)
    tp.parent.mkdir(parents=True, exist_ok=True)
    th.save(tp, "JPEG", quality=85)
    out = {"width": width, "height": height}
    if want_pdq:
        out["pdq_bits"], out["pdq_quality"] = pdq_of(rgb)
    return out


def audio_duration(path: str | Path) -> float | None:
    try:
        import av

        with av.open(str(path)) as c:
            if c.duration:
                return c.duration / 1_000_000
    except Exception:
        return None
    return None

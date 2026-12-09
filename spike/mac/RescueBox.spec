# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the standalone macOS RescueBox (spike). Build with spike/mac/build_mac.sh."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parents[1]
SRC_DIRS = [str(p) for p in sorted((ROOT / "src").iterdir()) if (p / "pyproject.toml").exists()]

# Plugin packages the workspace imports lazily (adapters), plus the workspace itself.
PLUGINS = [
    "image_similarity", "image_matching", "image_embeddings", "face_detection_recognition",
    "deepfake_detection", "age_and_gender_detection", "audio_transcription", "image_summary", "text_summary",
]

hiddenimports = ["frontend", "frontend.workspace"]
datas = [(str(ROOT / "frontend" / "icons"), "frontend/icons")]
binaries = []

for pkg in ["rb.workspace", "rb.lib", "frontend.workspace", *PLUGINS]:
    hiddenimports += collect_submodules(pkg, filter=lambda name: ".tests" not in name and ".test_" not in name)
for pkg in PLUGINS:
    # ONNX models, model configs and app-info.md files live inside the plugin packages.
    datas += collect_data_files(pkg, excludes=["**/tests/**", "**/__pycache__/**"])

# en_core_web_lg: spaCy model Presidio loads by name to redact essays (never imported directly, so list it).
for pkg in ["nicegui", "pgserver", "case_uco", "pdqhash", "faster_whisper", "en_core_web_lg", "spacy", "presidio_analyzer"]:
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += collect_submodules("uvicorn") + ["psycopg2", "webview", "webview.platforms.cocoa"]
for dist in ["nicegui", "fastapi", "uvicorn", "sentence-transformers", "onnxruntime", "pywebview", "en_core_web_lg", "spacy"]:
    datas += copy_metadata(dist)

a = Analysis(
    [str(ROOT / "spike" / "mac" / "rescuebox_app.py")],
    pathex=[str(ROOT), *SRC_DIRS],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "IPython", "jupyter", "notebook", "pytest", "frontend.chatbot", "frontend.pages"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RescueBox",
    console=False,
    argv_emulation=False,
    target_arch="arm64",
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="RescueBox")
app = BUNDLE(
    coll,
    name="RescueBox.app",
    icon=str(ROOT / "src-tauri" / "icons" / "icon.icns"),
    bundle_identifier="edu.umass.rescuebox.workspace-spike",
    info_plist={
        "CFBundleName": "RescueBox",
        "CFBundleDisplayName": "RescueBox",
        "CFBundleShortVersionString": "0.1.0",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
    },
)

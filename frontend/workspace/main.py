"""Entry point for the workspace spike UI.

Run: python -m frontend.workspace.main   (UI on http://localhost:8090)
"""

from __future__ import annotations

import os
from pathlib import Path

from nicegui import app, ui

import importlib
import sys

# Importing the page modules registers their @ui.page routes. Reload when already imported so the
# NiceGUI test plugin (which re-runs this file per test) gets the routes again.
for _name in ("jobs_ui", "guides_def", "pages_guided", "pages_core", "pages_tools", "pages_review", "pages_export"):
    _mod = f"frontend.workspace.{_name}"
    if _mod in sys.modules:
        importlib.reload(sys.modules[_mod])
    else:
        importlib.import_module(_mod)

ICONS = Path(__file__).resolve().parents[1] / "icons"

if __name__ in {"__main__", "__mp_main__"}:
    app.add_static_files("/icons", str(ICONS))
    ui.run(
        title="RescueBox (spike)",
        port=int(os.environ.get("RB_SPIKE_UI_PORT", "8090")),
        show=False,
        reload=False,
        storage_secret="rescuebox-spike-local",
        favicon=str(ICONS / "favicon.png"),
        reconnect_timeout=30,
    )

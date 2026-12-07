"""App shell: header with logo, case chip, section nav, settings gear and help menu."""

from __future__ import annotations

from contextlib import contextmanager

from nicegui import app, ui

from frontend.workspace import client as api

MAROON = "#881c1c"

NAV = [
    ("Cases", "/cases"),
    ("Import", "/import"),
    ("Transform", "/transform"),
    ("Investigate", "/investigate"),
    ("Review", "/review"),
    ("Export", "/export"),
    ("Jobs", "/jobs"),
]

CSS = f"""
<style>
:root {{ --rb-maroon: {MAROON}; }}
body {{ background: #f8fafc; }}
.rb-header {{ background: {MAROON}; }}
.rb-nav a {{ color: white; text-decoration: none; padding: 6px 10px; border-radius: 6px; font-weight: 600; }}
.rb-nav a:hover {{ background: rgba(255,255,255,.12); }}
.rb-nav a.active {{ border-bottom: 2px solid white; border-radius: 0; }}
.rb-card {{ background: white; border: 1px solid #e2e8f0; border-radius: 14px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }}
.rb-blur img, img.rb-blur, .rb-blur video {{ filter: blur(14px) grayscale(1); transition: filter .2s; }}
.rb-tile {{ position: relative; border-radius: 10px; overflow: hidden; background: #e2e8f0; cursor: pointer; }}
.rb-tile img {{ width: 100%; height: 150px; object-fit: cover; display: block; }}
.rb-tile.sel {{ outline: 3px solid {MAROON}; }}
.rb-tile.cur {{ outline: 3px solid #2563eb; }}
.rb-badge {{ position: absolute; top: 6px; right: 6px; background: rgba(15,23,42,.8); color: white; font-size: 12px; padding: 1px 7px; border-radius: 999px; }}
.rb-vchip {{ position: absolute; top: 6px; left: 6px; font-size: 11px; padding: 1px 7px; border-radius: 999px; color: white; }}
.v1 {{ background: #b91c1c; }} .v2 {{ background: #d97706; }} .v3 {{ background: #64748b; }}
.rb-chip {{ display: inline-block; font-size: 11px; padding: 1px 7px; margin: 1px; border-radius: 999px; background: #f1f5f9; border: 1px solid #cbd5e1; color: #334155; }}
.rb-muted {{ color: #64748b; }}
.q-btn.rb-primary {{ background: {MAROON} !important; color: white !important; }}
</style>
"""



def raw(html: str):
    """Trusted, app-generated HTML (NiceGUI 3 requires an explicit sanitize choice)."""
    return ui.html(html, sanitize=False)


def active_case_id() -> int | None:
    v = app.storage.user.get("active_case_id")
    return int(v) if v else None


def set_active_case(cid: int | None) -> None:
    app.storage.user["active_case_id"] = cid


async def active_case() -> dict | None:
    cid = active_case_id()
    if not cid:
        return None
    try:
        return await api.get(f"/cases/{cid}")
    except api.ApiError:
        set_active_case(None)  # unknown ids reset to "No case"
        return None


@contextmanager
def _noop():
    yield


async def frame(active: str = "", title: str | None = None, subtitle: str | None = None):
    """Render the header; returns the main content column (use as a context manager)."""
    ui.add_head_html(CSS)
    ui.colors(primary=MAROON)
    case = await active_case()
    try:
        cases = await api.get("/cases")
    except Exception:  # noqa: BLE001
        cases = []
    with ui.header().classes("rb-header items-center px-4 py-2 gap-4"):
        raw('<img src="/icons/logo.png" style="height:40px">').on("click", lambda: ui.navigate.to("/")).classes("cursor-pointer")
        chip = f"Case: {case['case_number']}" if case else "No case"
        with ui.button(chip + " ▾").props("flat dense no-caps").classes(
            "bg-black/20 text-white px-3 rounded-lg border border-white/20"
        ):
            with ui.menu():
                for c in cases:
                    def _open(c=c):
                        set_active_case(c["id"])
                        ui.navigate.reload()
                    ui.menu_item(f"Open {c['case_number']}", _open)
                if case:
                    ui.menu_item("Case page", lambda: ui.navigate.to(f"/cases/{case['id']}"))
                    ui.menu_item("Close case", lambda: (set_active_case(None), ui.navigate.reload()))
                ui.separator()
                ui.menu_item("New case…", lambda: ui.navigate.to("/cases?new=1"))
        ui.space()
        with ui.row().classes("rb-nav items-center gap-1"):
            for label, href in NAV:
                cls = "active" if label.lower() == active else ""
                raw(f'<a class="{cls}" href="{href}">{label}</a>')
        from frontend.workspace.jobs_ui import header_widgets  # noqa: PLC0415 — jobs_ui imports this module

        header_widgets()  # "N jobs running" + completion notifications
        ui.button(icon="settings", on_click=lambda: ui.navigate.to("/settings")).props("flat round dense color=white")
        with ui.button(icon="help_outline").props("flat round dense color=white"):
            with ui.menu():
                ui.menu_item("About this spike", lambda: ui.navigate.to("/about"))
                ui.menu_item("Classic RescueBox (port 8080)", lambda: ui.navigate.to("http://localhost:8080", new_tab=True))
    col = ui.column().classes("w-full max-w-7xl mx-auto px-6 py-6 gap-4")
    with col:
        if title:
            ui.label(title).classes("text-4xl font-bold text-slate-800")
        if subtitle:
            ui.label(subtitle).classes("text-lg rb-muted -mt-3")
    return col


def card():
    return ui.element("div").classes("rb-card p-5 w-full")


def fmt_eta(s: float | None) -> str:
    if s is None:
        return ""
    s = float(s)
    if s < 60:
        return f"{max(1, round(s))} s"
    if s < 3600:
        return f"{round(s / 60)} min"
    return f"{s / 3600:.1f} h"


def fmt_bytes(n: int | None) -> str:
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


def page_dialog() -> ui.dialog:
    """A dialog attached to the page layout rather than the current slot.

    Handlers run inside the slot of the element that fired them; a dialog created from a menu item would
    become a child of the closing menu and only appear after the next redraw.
    """
    with ui.context.client.layout:
        return ui.dialog()

"""App shell: header with logo, case chip, section nav, settings gear and help menu."""

from __future__ import annotations

import time
from contextlib import contextmanager

from nicegui import app, ui

from frontend.workspace import client as api

MAROON = "#881c1c"

NAV = [
    ("Guides", "/"),
    ("Cases", "/cases"),
    ("Archives", "/archives"),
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
.rb-back {{ position: sticky; top: 64px; z-index: 5; box-shadow: 0 0 0 8px #f8fafc; }}
.rb-tile {{ position: relative; border-radius: 10px; overflow: hidden; background: #e2e8f0; cursor: pointer; }}
.rb-tile img {{ width: 100%; height: 150px; object-fit: cover; display: block; }}
.rb-tile .why {{ position: absolute; left: 0; right: 0; bottom: 0; padding: 3px 7px; font-size: 11px; line-height: 1.25; color: white; background: rgba(15,23,42,.72); }}
.rb-tile .pick {{ position: absolute; top: 4px; right: 4px; background: rgba(255,255,255,.9); border-radius: 6px; }}
.rb-tile.picks .rb-badge {{ right: 34px; }}
.rb-tile.sel {{ outline: 3px solid {MAROON}; }}
.rb-tile.cur {{ outline: 3px solid #2563eb; }}
.rb-badge {{ position: absolute; top: 6px; right: 6px; background: rgba(15,23,42,.8); color: white; font-size: 12px; padding: 1px 7px; border-radius: 999px; }}
.rb-vchip {{ position: absolute; top: 6px; left: 6px; font-size: 11px; padding: 1px 7px; border-radius: 999px; color: white; }}
.v1 {{ background: #b91c1c; }} .v2 {{ background: #d97706; }} .v3 {{ background: #64748b; }}
.rb-chip {{ display: inline-block; font-size: 11px; padding: 1px 7px; margin: 1px; border-radius: 999px; background: #f1f5f9; border: 1px solid #cbd5e1; color: #334155; }}
/* Review: non-image items in the image grid, the text list, and the reader */
.rb-icon-tile {{ height: 150px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; color: #475569; padding: 8px; text-align: center; }}
.rb-icon-tile .material-icons {{ font-size: 44px; }}
.rb-icon-tile .k {{ font-size: 11px; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; }}
.rb-icon-tile .n {{ font-size: 11px; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.rb-row {{ padding: 8px 10px; border-radius: 10px; background: white; border: 1px solid #e2e8f0; cursor: pointer; }}
.rb-row:hover {{ border-color: #94a3b8; }}
.rb-row.cur {{ outline: 2px solid #2563eb; border-color: transparent; }}
.rb-row-inner {{ display: flex; gap: 10px; align-items: flex-start; width: 100%; }}
.rb-row-inner > .material-icons {{ font-size: 22px; color: #64748b; margin-top: 1px; }}
.rb-row-main {{ min-width: 0; flex: 1; }}
.rb-row-head {{ display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }}
.rb-row-head .name {{ font-weight: 600; overflow-wrap: anywhere; }}
.rb-new {{ background: #b45309; color: white; font-size: 11px; font-weight: 600; padding: 1px 7px; border-radius: 999px; white-space: nowrap; }}
.rb-new.tile {{ position: absolute; top: 28px; left: 6px; }}
.rb-row .rb-vchip, .rb-row .rb-badge {{ position: static; white-space: nowrap; }}
.rb-snip {{ font-size: 13px; color: #334155; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-top: 2px; }}
.rb-snip.none {{ color: #94a3b8; font-style: italic; }}
.rb-blur-text {{ filter: blur(5px); user-select: none; }}
.rb-reader-text {{ position: relative; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13.5px; line-height: 1.55; max-height: 56vh; overflow: auto; background: #f8fafc; border: 1px solid #e2e8f0; padding: 10px 12px; border-radius: 8px; }}
.rb-reader-text.mono {{ font-family: ui-monospace, Menlo, monospace; font-size: 12.5px; }}
.rb-find {{ background: #fde68a; border-radius: 2px; }}
.rb-find-cur {{ background: #f59e0b; color: #111827; }}
.rb-hit {{ background: #dbeafe; }}
.rb-pii {{ background: #fce7f3; border-bottom: 1px dashed #db2777; }}
.rb-ts {{ color: #2563eb; cursor: pointer; font-family: ui-monospace, Menlo, monospace; }}
.rb-ts:hover {{ text-decoration: underline; }}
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
    except Exception:  # noqa: BLE001  the server isn't answering; keep the open case for when it does
        return None


@contextmanager
def _noop():
    yield


async def frame(active: str = "", title: str | None = None, subtitle: str | None = None, guided: bool = False, nav: bool = True):
    """Render the header; returns the main content column (use as a context manager).

    guided: the start screen and guided workflows show a plain header, with one way into the workspace and its sections.
    nav: False leaves out that header's links (the start screen has its own button for the workspace).
    """
    ui.add_head_html(CSS)
    ui.colors(primary=MAROON)
    case = await active_case()
    try:
        cases = await api.get("/cases")
    except Exception:  # noqa: BLE001
        cases = []
    with ui.header().classes("rb-header items-center px-4 py-2 gap-4"):
        raw('<img src="/icons/logo.png" style="height:40px">').on("click", lambda: ui.navigate.to("/")).classes("cursor-pointer")
        if guided:
            ui.label("RescueBox").classes("text-white text-lg font-bold")
            ui.space()
            if nav:
                with ui.row().classes("rb-nav items-center gap-1"):
                    raw('<a href="/">Home</a><a href="/workspace">Workspace</a>')
        else:
            _workspace_header(active, case, cases)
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


def _workspace_header(active: str, case: dict | None, cases: list[dict]) -> None:
    """Case menu and the links to every section."""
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


BREAK_GAP_S = 600  # away this long counts as a break
BREAK_CHECK_S = 30


def break_reminder(minutes: int) -> None:
    """Suggest a break after `minutes` of reviewing without one (Settings; 0 = never). The time carries over between pages.

    Only one reminder is open at a time: the time starts again once it is closed, in every tab.
    """
    if minutes <= 0:
        return
    shown: ui.dialog | None = None

    async def check() -> None:
        nonlocal minutes, shown
        if minutes <= 0 or not ui.context.client.has_socket_connection:
            return
        u, now = app.storage.user, time.time()
        if now - u.get("viewing_last", 0) > BREAK_GAP_S or (shown and shown.value):
            u["viewing_since"] = now
        u["viewing_last"] = now
        if now - u.get("viewing_since", now) < minutes * 60:
            return
        # Another tab may have changed the setting or turned reminders off since this page was opened.
        minutes = next((int(s["value"] or 0) for s in await api.get("/settings") if s["key"] == "break_minutes"), 0)
        if minutes <= 0 or now - u.get("viewing_since", now) < minutes * 60:
            return
        u["viewing_since"] = now
        shown = _break_dialog(minutes)

    ui.timer(BREAK_CHECK_S, check)


def _break_dialog(minutes: int) -> ui.dialog:
    async def silence() -> None:
        """Turn reminders off if the box is ticked, however the reminder was closed."""
        if quiet.value:
            await api.put("/settings/break_minutes", {"value": 0})
            ui.notify("Break reminders are off. You can turn them on again in Settings.")

    async def leave() -> None:
        await silence()
        ui.navigate.to("/")

    with page_dialog() as dlg, ui.card().classes("w-[460px]"):
        ui.label("Time for a break?").classes("text-xl font-bold")
        ui.label(f"You've been working on this for about {minutes} minutes. This material is hard to look at, and a few minutes away "
                 "from it helps. Your work is saved.").classes("text-sm")
        quiet = ui.checkbox("Don't remind me again")
        with ui.row().classes("w-full justify-end"):
            ui.button("Keep going", on_click=dlg.close).props("flat no-caps")
            ui.button("Take a break", on_click=leave).props("no-caps").classes("rb-primary")
    dlg.on_value_change(lambda e: None if e.value else silence())
    dlg.open()
    return dlg

"""How jobs show up in the UI.

* Fire-and-forget pages (Import, Transform, Export) show a "Submitted" notice with **View job**; the form stays ready.
* Interactive pages (Investigate, Review preparation) show a one-line :class:`StatusLine` and then the outcome in place.
* Every page has a header indicator ("⟳ N jobs running") and a completion notification for the jobs this user
  submitted, with the job's main action, so leaving a page never loses a result.
* ``/jobs/{id}`` shows full step-by-step progress, Cancel, and the result actions.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from typing import Any

from nicegui import app, ui

from frontend.workspace import client as api
from frontend.workspace.components import JobProgress
from frontend.workspace.shell import active_case_id, fmt_eta, frame

STATUS = {
    "queued": ("Queued", "grey"),
    "running": ("Processing", "primary"),
    "succeeded": ("Complete", "green"),
    "failed": ("Failed", "red"),
    "canceled": ("Canceled", "grey"),
    "interrupted": ("Interrupted", "orange"),
}
ACTIVE = ("queued", "running")


def open_folder(path: str) -> None:
    """Reveal a file or folder in Finder / Explorer (the spike runs on the investigator's own machine)."""
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", path])
    else:
        subprocess.Popen(["xdg-open", path])


def open_file(path: str) -> None:
    """Open a file with its default application (e.g. a PDF in Preview)."""
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
    elif sys.platform == "win32":
        import os  # noqa: PLC0415

        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", path])


def job_actions(j: dict) -> list[tuple[str, str, Callable[[], Any]]]:
    """(label, icon, handler) for what to do with a finished job's result."""
    if j["status"] != "succeeded":
        return []
    s = j.get("result_summary") or {}
    t = j["type"]
    go = ui.navigate.to
    guide = (j.get("params") or {}).get("guide")
    if guide:  # started from a guided workflow: lead back to that step
        acts = [("Back to your steps", "route", lambda: go(f"/guide/{guide['id']}?step={guide['step']}"))]
        if t == "export" and s.get("path"):
            acts.append(("Open folder", "folder_open", lambda: open_folder(s["path"])))
        return acts
    if t == "tool":
        return [("Open results", "grid_view", lambda: go(f"/investigate/{j['tool_key']}?job={j['id']}"))]
    if t == "review_prepare" and s.get("session_id"):
        return [("Open review", "rate_review", lambda: go(f"/review/session/{s['session_id']}"))]
    if t == "export" and s.get("path"):
        return [("Open folder", "folder_open", lambda: open_folder(s["path"]))]
    if t in ("import", "transform"):
        acts: list[tuple[str, str, Callable[[], Any]]] = []
        if t == "transform" and j.get("reviewable"):  # the run made output that still exists
            acts.append(("Review", "rate_review", lambda: review_transform(j)))
        if j.get("case_id"):
            acts.append(("Open case", "work", lambda: go(f"/cases/{j['case_id']}")))
        elif t == "import" and s.get("archive_id"):
            acts.append(("Investigate it", "search", lambda: go(f"/investigate?archive={s['archive_id']}")))
        return acts
    return []


def open_review(r: dict) -> None:
    """Go to a review session the backend just created; r["vias"]: the kinds of text to show first ("Text from")."""
    from urllib.parse import urlencode  # noqa: PLC0415

    q = f"?{urlencode({'vias': ','.join(r['vias'])})}" if r.get("vias") else ""
    ui.navigate.to(f"/review/session/{r['session_id']}{q}")


async def review_transform(j: dict) -> None:
    """Open a text review of what a Transform run generated, showing the new kind of text first."""
    try:
        r = await api.post(f"/jobs/{j['id']}/review", {"case_id": active_case_id()})
    except api.ApiError as e:
        ui.notify(e.detail, type="warning")
        return
    open_review(r)


def message(j: dict) -> str:
    s = j.get("result_summary") or {}
    if j["status"] == "succeeded":
        if s.get("message"):
            return s["message"]
        if j["type"] == "import" and s.get("label"):
            return f"Import complete — data archive '{s['label']}': {s['n_files']} files." + (
                f" Attached to {', '.join(s['cases'])}." if s.get("cases") else "")
        return f"{j['title']} — complete"
    label = STATUS.get(j["status"], (j["status"], ""))[0].lower()
    err = (j.get("error") or "").splitlines()[0][:200] if j.get("error") else ""
    return f"{j['title']} — {label}" + (f": {err}" if err else "")


# ---------------------------------------------------------------------------
# Watching the jobs this user submitted (for completion notifications)
# ---------------------------------------------------------------------------
def watch(job_id: int, inline: bool = False) -> None:
    """Notify on completion. inline=True: this page shows the outcome itself, so don't notify while it is open."""
    ids = list(app.storage.user.get("watch_jobs", []))
    if job_id not in ids:
        app.storage.user["watch_jobs"] = ids + [job_id]
    if inline:
        app.storage.client.setdefault("inline_jobs", []).append(job_id)


def _live() -> bool:
    """Is someone looking at this page? A page that was navigated away from stays alive (disconnected) for the
    reconnect timeout; it must not show, or use up, notifications meant for the page the user is on now."""
    return ui.context.client.has_socket_connection


def _unwatch(job_id: int) -> None:
    app.storage.user["watch_jobs"] = [i for i in app.storage.user.get("watch_jobs", []) if i != job_id]


def header_widgets() -> None:
    """Header indicator + completion toasts. Called by frame() inside the header row."""
    indicator = ui.button().props("flat dense no-caps icon=autorenew").classes("text-white bg-white/10 px-3 rounded-lg")
    indicator.set_visibility(False)
    with ui.context.client.layout:
        toasts = ui.column().classes("fixed bottom-4 right-4 gap-2 items-end").style("z-index: 3000")
    state: dict[str, Any] = {"target": "/jobs"}
    indicator.on_click(lambda: ui.navigate.to(state["target"]))

    def toast(j: dict) -> None:
        ok = j["status"] == "succeeded"
        with toasts:
            with ui.element("div").classes("rb-card p-3 w-[420px] max-w-[90vw] shadow-lg") as box:
                with ui.row().classes("w-full items-start no-wrap gap-2"):
                    ui.icon("check_circle" if ok else "error").classes("text-xl " + ("text-green-600" if ok else "text-red-600"))
                    ui.label(message(j)).classes("text-sm grow")
                    ui.button(icon="close", on_click=box.delete).props("flat dense round size=sm")
                with ui.row().classes("w-full justify-end gap-1"):
                    ui.button("View job", on_click=lambda: ui.navigate.to(f"/jobs/{j['id']}")).props("flat dense no-caps")
                    for label, icon, fn in job_actions(j):
                        ui.button(label, icon=icon, on_click=fn).props("flat dense no-caps color=primary")
        # stays until closed (or the user leaves the page)

    async def poll() -> None:
        if not _live():
            return
        try:
            active = await api.get("/jobs", active=True, limit=20)
        except Exception:  # noqa: BLE001 — backend restarting; try again next tick
            return
        n = len(active)
        indicator.set_visibility(n > 0)
        if n:
            indicator.text = f"{n} job{'s' if n > 1 else ''} running"
            state["target"] = f"/jobs/{active[0]['id']}" if n == 1 else "/jobs"
        inline = set(app.storage.client.get("inline_jobs", []))
        active_ids = {j["id"] for j in active}
        for jid in list(app.storage.user.get("watch_jobs", [])):
            if jid in active_ids:
                continue
            try:
                j = await api.get(f"/jobs/{jid}")
            except api.ApiError:
                _unwatch(jid)
                continue
            if j["status"] in ACTIVE:
                continue
            _unwatch(jid)
            if jid not in inline:
                toast(j)

    ui.timer(2.0, poll)
    ui.timer(0.1, poll, once=True)


# ---------------------------------------------------------------------------
# Building blocks for pages
# ---------------------------------------------------------------------------
def submitted_notice(container: ui.element, job_id: int, title: str, on_done: Callable[[dict], Any] | None = None) -> None:
    """Fire-and-forget pages: confirm the submission and link to the job; the form stays ready.

    The notice removes itself when the job finishes (the completion notification takes over), then calls on_done(job).
    """
    watch(job_id)
    container.clear()
    with container, ui.row().classes("w-full items-center gap-3 rb-card px-4 py-3") as notice:
        ui.icon("schedule_send").classes("text-2xl text-[#881c1c]")
        with ui.column().classes("gap-0 grow"):
            ui.label(f"Submitted: {title}").classes("font-semibold")
            ui.label("It runs in the background — you can keep working. You'll get a notification when it finishes.").classes("text-sm rb-muted")
        ui.button("View job", icon="open_in_new", on_click=lambda: ui.navigate.to(f"/jobs/{job_id}")).props("outline no-caps")

        async def check() -> None:  # the timer lives inside the notice, so a newer submission's clear() stops it
            if not _live() or notice.is_deleted:
                return
            try:
                j = await api.get(f"/jobs/{job_id}")
            except Exception:  # noqa: BLE001 — backend restarting; try again next tick
                return
            if j["status"] in ACTIVE:
                return
            timer.deactivate()
            notice.delete()
            if on_done:
                r = on_done(j)
                if hasattr(r, "__await__"):
                    await r

        timer = ui.timer(2.0, check)
    ui.run_javascript(f"setTimeout(() => {{ const el = getHtmlElement({container.id}); el.style.scrollMarginTop = '72px';"
                      " el.scrollIntoView({behavior: 'smooth', block: 'start'}); }, 50)")


class StatusLine:
    """Interactive pages: one line — status, current step, ETA, Cancel — then on_done(job) in place."""

    def __init__(self, job_id: int, on_done: Callable[[dict], Any] | None = None, reveal: bool = True):
        """reveal: scroll the line into view (off when restoring a run on page load)."""
        self.job_id = job_id
        self.on_done = on_done
        self.finished = False
        watch(job_id, inline=True)
        self.row = ui.row().classes("w-full items-center gap-3 rb-card px-4 py-3").style("scroll-margin: 72px 0 24px")
        self.timer = ui.timer(1.0, self.refresh)
        if reveal:
            ui.run_javascript(f"setTimeout(() => getHtmlElement({self.row.id}).scrollIntoView("
                              "{behavior: 'smooth', block: 'nearest'}), 100)")
        ui.timer(0.05, self.refresh, once=True)

    async def refresh(self) -> None:
        if self.finished or not _live():
            return
        try:
            j = await api.get(f"/jobs/{self.job_id}")
        except Exception:  # noqa: BLE001
            return
        self.render(j)
        if j["status"] not in ACTIVE:
            self.finished = True
            self.timer.deactivate()
            _unwatch(self.job_id)
            if self.on_done:
                r = self.on_done(j)
                if hasattr(r, "__await__"):
                    await r

    def render(self, j: dict) -> None:
        label, color = STATUS.get(j["status"], (j["status"], "grey"))
        steps = j["steps"]
        cur = next((i for i, s in enumerate(steps) if s["status"] == "running"), None)
        if cur is None:
            cur = next((i for i, s in enumerate(steps) if s["status"] == "pending"), None)
        self.row.clear()
        with self.row:
            if j["status"] in ACTIVE:
                ui.spinner(size="sm", color="primary")
            ui.badge(label, color=color)
            if j["status"] in ACTIVE:
                if cur is not None and steps:
                    st = steps[cur]
                    what = st["label"] + (f" — {st['done']}/{st['total']}" if st["total"] else "")
                    ui.label(f"{what} (step {cur + 1} of {len(steps)})").classes("text-sm")
                elif j["status"] == "queued":
                    ui.label("Waiting for the job ahead of it to finish").classes("text-sm rb-muted")
                ui.space()
                left = sum((s["eta_s"] or 0) for s in steps if s["status"] in ("pending", "running"))
                if left:
                    ui.label(f"≈ {fmt_eta(left)} left").classes("text-sm rb-muted")
                ui.button("Cancel", on_click=lambda: api.post(f"/jobs/{self.job_id}/cancel")).props("flat dense color=red no-caps")
            else:
                ui.label(message(j)).classes("text-sm " + ("text-green-800 font-semibold" if j["status"] == "succeeded" else "text-red-700"))
                ui.space()
                ui.button("Details", on_click=lambda: ui.navigate.to(f"/jobs/{self.job_id}")).props("flat dense no-caps")


# ---------------------------------------------------------------------------
# Job detail page
# ---------------------------------------------------------------------------
@ui.page("/jobs/{jid}")
async def job_page(jid: int) -> None:
    try:
        j = await api.get(f"/jobs/{jid}")
    except api.ApiError:
        col = await frame("jobs", "Job not found")
        with col:
            ui.link("All jobs", "/jobs")
        return
    app.storage.client.setdefault("inline_jobs", []).append(jid)  # the outcome shows here; no toast on this page
    col = await frame("jobs", j["title"], f"Job #{jid} · submitted {str(j['created_at'])[:19].replace('T', ' ')}")
    # Back = the browser's Back (e.g. to the Investigate run this came from). Opened with nothing in this app to go back
    # to (new tab, bookmark): the run's results for an Investigate job, else the Jobs list.
    fallback = f"/investigate/{j['tool_key']}?job={jid}" if j["type"] == "tool" and j.get("tool_key") else "/jobs"
    back_js = f"if (document.referrer.startsWith(location.origin)) history.back(); else location.href = '{fallback}';"
    with col:
        ui.button("Back", icon="arrow_back", on_click=lambda: ui.run_javascript(back_js)).props("flat no-caps").classes("-mt-2 -ml-2")
        with ui.element("div").classes("rb-card p-5 w-full"):
            outcome = ui.column().classes("w-full gap-2")

            async def done(jj: dict) -> None:
                if _live():
                    _unwatch(jid)  # seen here; no toast needed
                outcome.clear()
                with outcome:
                    ok = jj["status"] == "succeeded"
                    ui.label(message(jj)).classes("font-semibold " + ("text-green-800" if ok else "text-red-700"))
                    acts = job_actions(jj)
                    if acts:
                        with ui.row().classes("gap-2"):
                            for label, icon, fn in acts:
                                ui.button(label, icon=icon, on_click=fn).classes("rb-primary")
            JobProgress(jid, done)
        ui.button("All jobs", icon="list", on_click=lambda: ui.navigate.to("/jobs")).props("flat no-caps").classes("-ml-2")

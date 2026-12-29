"""Start screen and guided workflows.

`/` asks what the user needs to do: one of the workflows in guides_def, or a manual review in the workspace. `/guide/{id}`
shows one step at a time. Each step is made of blocks that drive the existing sections (import, transform, search, review,
tags, export) on an ordinary case, so the same work can continue in the workspace at any point.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from html import escape
from pathlib import PurePath
from typing import Any

from nicegui import ui

from frontend.workspace import client as api
from frontend.workspace.components import JobProgress, browse, path_input, tag_dialog
from frontend.workspace.guides_def import SEARCH, WORKFLOWS, Step, Workflow, in_words, standing, steps_in_words
from frontend.workspace.jobs_ui import ACTIVE, StatusLine, open_file, open_folder, unwatch, watch
from frontend.workspace.shell import break_reminder, card, fmt_eta, frame, page_dialog, raw, set_active_case

NEW_TAG = "New material"
CATEGORY = {1: "Relevant", 2: "Second look", 3: "Not relevant"}
KINDS = {"image": "image", "video": "video", "audio": "recording", "document": "document", "text": "text file", "other": "other file"}
CANT_OPEN = {  # what people try to add that RescueBox can't read, and what to ask for instead
    (".e01", ".ex01", ".l01", ".lx01", ".aff4", ".aff", ".dd", ".raw", ".img", ".vmdk"):
        "This is a forensic image of a drive. RescueBox can't open it. Ask the examiner to export the files to a folder.",
    (".zip", ".7z", ".rar", ".tar", ".gz"): "This is a compressed file. Extract it first, then choose the folder it creates.",
    (".ufd", ".ufdx", ".clbx", ".xry", ".oxy"): "RescueBox can't open this kind of phone extraction. Ask the examiner for a .ufdr report or a folder of files.",
}
QUICK_S = 60  # a search that takes no longer than this is run again by itself when something it rests on has changed
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic")


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def kinds_text(by_kind: dict) -> str:
    return ", ".join(plural(v, KINDS.get(k, k)) for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1]))


def sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def note(text: str, icon: str = "info", tone: str = "slate", under: Callable[[], None] | None = None) -> None:
    """under: draws what goes below the text."""
    colors = {"slate": "bg-slate-50 text-slate-700", "amber": "bg-amber-50 text-amber-900", "green": "bg-green-50 text-green-900", "red": "bg-red-50 text-red-800"}
    with ui.row().classes(f"w-full items-start gap-2 no-wrap rounded-lg px-3 py-2 {colors[tone]}"):
        ui.icon(icon).classes("text-lg mt-0.5")
        with ui.column().classes("gap-2 min-w-0"):
            ui.label(text).classes("text-sm")
            if under:
                under()


def lead(text: str) -> None:
    """How far an automatic result can be trusted."""
    note(text, "rule", "amber")


def ago(v: str | None) -> str:
    if not v:
        return ""
    s = (datetime.now().astimezone() - datetime.fromisoformat(str(v))).total_seconds()
    if s < 3600:
        return plural(max(1, round(s / 60)), "minute") + " ago"
    return plural(round(s / 3600), "hour") + " ago" if s < 86400 else plural(round(s / 86400), "day") + " ago"


# ---------------------------------------------------------------------------
# Start screen
# ---------------------------------------------------------------------------
def progress_text(g: dict) -> str:
    wf = WORKFLOWS[g["workflow"]]
    i = place(g, wf)
    return f"Step {i + 1} of {len(wf.steps)}: {wf.steps[i].title}"


def place(g: dict, wf: Workflow) -> int:
    """Where this guide was left. If that step no longer exists, the first one that isn't done."""
    keys = [s.key for s in wf.steps]
    return keys.index(g["step"]) if g["step"] in keys else next((i for i, k in enumerate(keys) if k not in g["done"]), 0)


@ui.page("/")
async def start() -> None:
    col = await frame("guides", guided=True, nav=False)
    try:
        saved = [g for g in await api.get("/guides", open_only=False) if g["workflow"] in WORKFLOWS]
    except Exception:  # noqa: BLE001
        saved = None
    with col, ui.row().classes("w-full items-start justify-between gap-4 no-wrap"):
        with ui.column().classes("gap-1"):
            ui.label("What do you need to do?").classes("text-4xl font-bold text-slate-800")
            ui.label("Choose what fits your situation. RescueBox takes you through it one step at a time.").classes("text-lg rb-muted")
        with ui.column().classes("shrink-0 gap-2 items-stretch"):
            ui.button("Open workspace", icon="dashboard_customize", on_click=lambda: ui.navigate.to("/workspace")).props("outline no-caps align=left")
            n_done = sum(1 for g in saved or [] if g["finished_at"])
            ui.button("Completed tasks" + (f" ({n_done})" if n_done else ""), icon="task_alt", on_click=lambda: ui.navigate.to("/completed")).props("outline no-caps align=left")
    if saved is None:
        with col:
            note("RescueBox can't reach its server. Check that it's running, then reload this page.", "error", "red")
        return
    guides = [g for g in saved if not g["finished_at"]]
    with col:
        if guides:
            ui.label("Pick up where you left off").classes("text-lg font-bold")
            for g in guides[:5]:
                with ui.row().classes("rb-card w-full items-center px-4 py-3 gap-3 no-wrap"):
                    ui.icon(WORKFLOWS[g["workflow"]].icon).classes("text-2xl text-[#881c1c]")
                    with ui.column().classes("gap-0 grow"):
                        ui.label(f"{g['case_number']}: {WORKFLOWS[g['workflow']].title}").classes("font-semibold")
                        ui.label(" · ".join(x for x in (progress_text(g), f"last worked on {ago(g['updated_at'])}",
                                                        f"with {g['state']['owner']}" if g["state"].get("owner") else "") if x)).classes("text-sm rb-muted")
                    ui.button("Continue", on_click=lambda g=g: ui.navigate.to(f"/guide/{g['id']}")).props("no-caps").classes("rb-primary")
                    ui.button(icon="close", on_click=lambda g=g: forget(g)).props("flat round dense").tooltip("Remove from this list")
            if len(guides) > 5:
                with ui.expansion(f"{len(guides) - 5} more").classes("w-full"):
                    for g in guides[5:]:
                        ui.link(f"{g['case_number']}: {WORKFLOWS[g['workflow']].title}", f"/guide/{g['id']}")
            ui.label("Start something new").classes("text-lg font-bold mt-2")
        with ui.element("div").classes("w-full grid gap-4").style("grid-template-columns: repeat(auto-fill, minmax(340px, 1fr))"):
            for wf in WORKFLOWS.values():
                with ui.element("div").classes("rb-card p-5 cursor-pointer hover:shadow-md").on("click", lambda w=wf: ui.navigate.to(f"/guides/new/{w.key}")).props(
                        'role=button tabindex=0').on("keydown.enter", lambda w=wf: ui.navigate.to(f"/guides/new/{w.key}")):
                    with ui.row().classes("items-center gap-3 no-wrap"):
                        ui.icon(wf.icon).classes("text-3xl text-[#881c1c]")
                        ui.label(wf.situation).classes("text-lg font-bold leading-tight")
                    ui.label(wf.title).classes("text-sm font-semibold mt-2")
                    ui.label(wf.summary).classes("text-sm rb-muted")
        with ui.row().classes("items-center gap-2 rb-muted text-sm"):
            ui.icon("lock")
            ui.label("Everything runs on this computer. RescueBox doesn't send evidence to an online service.")


@ui.page("/completed")
async def completed() -> None:
    col = await frame("guides", "Completed tasks", "Open one to see its result or change something.", guided=True)
    guides = sorted((g for g in await api.get("/guides", open_only=False) if g["workflow"] in WORKFLOWS and g["finished_at"]),
                    key=lambda g: g["finished_at"], reverse=True)
    with col:
        if not guides:
            ui.label("Nothing here yet. A task is listed here after you click Finish on its last step.").classes("rb-muted")
        for g in guides:
            wf = WORKFLOWS[g["workflow"]]
            with ui.row().classes("rb-card w-full items-center px-4 py-3 gap-3 no-wrap"):
                ui.icon(wf.icon).classes("text-2xl text-[#881c1c]")
                with ui.column().classes("gap-0 grow"):
                    ui.label(f"{g['case_number']}: {wf.title}").classes("font-semibold")
                    ui.label(" · ".join(x for x in (f"finished {ago(g['finished_at'])}", f"with {g['state']['owner']}" if g["state"].get("owner") else "") if x)).classes(
                        "text-sm rb-muted")
                path = await report_path(g)
                if path:
                    ui.button("Open the report", icon="description", on_click=lambda p=path: open_file(p)).props("flat no-caps")
                ui.button("Open", on_click=lambda g=g, wf=wf: ui.navigate.to(f"/guide/{g['id']}?step={wf.steps[-1].key}")).props("no-caps").classes("rb-primary")
                ui.button(icon="close", on_click=lambda g=g: forget(g)).props("flat round dense").tooltip("Remove from this list")


async def report_path(g: dict) -> str | None:
    if not g["state"].get("report_job"):
        return None
    try:
        j = await api.get(f"/jobs/{g['state']['report_job']}")
    except api.ApiError:
        return None
    return (j.get("result_summary") or {}).get("path") if j["status"] == "succeeded" else None


def forget(g: dict) -> None:
    with page_dialog() as dlg, ui.card().classes("w-[520px]"):
        ui.label("Remove this from the list?").classes("text-xl font-bold")
        ui.label(("The report file stays where it was saved, but you can't open this task here again." if g["finished_at"] else "RescueBox forgets which step you were on.")
                 + f" Case {g['case_number']} stays in the workspace with its files, tags, and categories.").classes("text-sm")

        async def go() -> None:
            await api.delete(f"/guides/{g['id']}")
            ui.navigate.reload()

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
            ui.button("Remove", on_click=go).props("no-caps").classes("rb-primary")
    dlg.open()


# ---------------------------------------------------------------------------
# Starting a workflow: what it involves, and the case it is filed under
# ---------------------------------------------------------------------------
class CasePicker:
    """A new case, or one that's already in RescueBox. fix: the case to offer correcting the number of."""

    def __init__(self, wf: Workflow, cases: list[dict], fix: dict | None = None):
        self.wf, self.fix = wf, fix
        opts = {"new": "Start a new case", "old": "Use a case that's already in RescueBox"}
        if fix:
            opts = {"new": "Start a new case", "old": "Use another case", "fix": "Correct the number"}
        self.mode = ui.toggle(opts, value="new").props("no-caps")
        with ui.column().classes("w-full gap-3").bind_visibility_from(self.mode, "value", value="new"):
            self.number = ui.input(wf.case_label).props(f'outlined autofocus hint="{wf.case_hint}"').classes("w-full")
            self.who = ui.input("Your name").props("outlined").classes("w-full")
        with ui.column().classes("w-full").bind_visibility_from(self.mode, "value", value="old"):
            self.old = None
            if cases:
                self.old = ui.select({c["id"]: f"{c['case_number']} ({plural(c['n_files'], 'file')})" for c in cases}, label="Case", with_input=True).props(
                    "outlined").classes("w-full")
            else:
                ui.label("There are no other cases in RescueBox." if fix else "There are no cases in RescueBox yet.").classes("rb-muted")
        if fix:
            with ui.column().classes("w-full gap-1").bind_visibility_from(self.mode, "value", value="fix"):
                self.fixed = ui.input(wf.case_label, value=fix["case_number"]).props("outlined").classes("w-full")
                ui.label("This renames the case everywhere in RescueBox. Your work on it stays as it is.").classes("text-sm rb-muted")

    async def get(self) -> tuple[int, str] | None:
        """(case id, your name), or None after saying what's missing."""
        mode, label = self.mode.value, self.wf.case_label.replace("Case", "case")
        if mode == "old":
            if self.old is None or not self.old.value:
                ui.notify("Choose a case", type="warning")
                return None
            return int(self.old.value), ""
        number = ((self.fixed if mode == "fix" else self.number).value or "").strip()
        if not number:
            ui.notify(f"Enter the {label}", type="warning")
            return None
        try:
            if mode == "fix":
                await api.patch(f"/cases/{self.fix['id']}", {"case_number": number})
                return self.fix["id"], ""
            c = await api.post("/cases", {"case_number": number, "investigators": self.who.value or ""})
        except api.ApiError as e:
            other = "Use another case" if self.fix else "Use a case that's already in RescueBox"
            ui.notify(f"There's already a case “{number}”. To work on it, choose “{other}”." if e.status == 409 else e.detail, type="warning")
            return None
        return c["id"], (self.who.value or "").strip()


async def change_case(ctx: Guide) -> None:
    cases = [c for c in await api.get("/cases") if c["id"] != ctx.cid]
    added = [a for a in ctx.archives if str(a["id"]) in (ctx.state.get("imports") or {})]
    with page_dialog() as dlg, ui.card().classes("w-[640px] max-w-[95vw]"), ui.column().classes("w-full gap-3"):
        ui.label("Change the case").classes("text-xl font-bold")
        ui.label(f"Now: {ctx.g['case_number']}").classes("rb-muted")
        picker = CasePicker(ctx.wf, cases, fix={"id": ctx.cid, "case_number": ctx.g["case_number"]})
        move = None
        with ui.column().classes("w-full gap-1").bind_visibility_from(picker.mode, "value", backward=lambda v: v != "fix"):
            if added:
                move = ui.checkbox(f"Move the files I added here ({', '.join(a['label'] for a in added)}) to that case", value=True)
            if ctx.g["done"]:
                ui.label(f"You'll start again at step 1. The categories and tags you've already chosen stay in {ctx.g['case_number']}.").classes("text-sm rb-muted")

        async def go() -> None:
            if (chosen := await picker.get()) is None:
                return
            cid, owner = chosen
            if cid != ctx.cid:
                await api.post(f"/guides/{ctx.id}/case", {"case_id": cid, "step": ctx.wf.steps[0].key, "move_files": bool(move and move.value)})
                if owner:
                    await api.patch(f"/guides/{ctx.id}", {"state": {"owner": owner}})
            ui.navigate.to(f"/guide/{ctx.id}")

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
            ui.button("Change", on_click=go).props("no-caps").classes("rb-primary")
    dlg.open()


@ui.page("/guides/new/{key}")
async def new_guide(key: str) -> None:
    wf = WORKFLOWS.get(key)
    if wf is None:
        ui.navigate.to("/")
        return
    col = await frame("guides", wf.title, wf.summary, guided=True)
    cases = await api.get("/cases")
    with col, ui.row().classes("w-full gap-6 items-start no-wrap"):
        with ui.column().classes("w-80 shrink-0 gap-2"):
            ui.label("WHAT YOU'LL DO").classes("text-xs font-bold rb-muted")
            for i, s in enumerate(wf.steps, 1):
                ui.label(f"{i}. {s.title}").classes("text-sm")
            ui.label("WHAT YOU'LL GET").classes("text-xs font-bold rb-muted mt-3")
            ui.label(wf.result).classes("text-sm")
            ui.label("You can stop at any time and pick up where you left off.").classes("text-sm rb-muted mt-3")
        with card().classes("grow"), ui.column().classes("w-full gap-3"):
            picker = CasePicker(wf, cases)

            async def go() -> None:
                if (chosen := await picker.get()) is None:
                    return
                cid, owner = chosen
                g = await api.post("/guides", {"workflow": key, "case_id": cid, "step": wf.steps[0].key})
                have = [a["id"] for a in await api.get("/archives", case_id=cid) if a["kind"] != "derived"]
                await api.patch(f"/guides/{g['id']}", {"state": {"evidence": have, "owner": owner or None}})
                ui.navigate.to(f"/guide/{g['id']}")

            picker.number.on("keydown.enter", go)
            ui.button("Start", icon="arrow_forward", on_click=go).props("no-caps").classes("rb-primary self-start")


# ---------------------------------------------------------------------------
# A workflow in progress
# ---------------------------------------------------------------------------
class Guide:
    """One open guide page: its saved progress, and what the blocks of a step share."""

    def __init__(self, g: dict, step: Step):
        self.g, self.step, self.wf = g, step, WORKFLOWS[g["workflow"]]
        self.id, self.cid = g["id"], g["case_id"]
        self.body: ui.column | None = None
        self.archives: list[dict] = []
        self.everywhere: list[dict] = []
        self.settings: dict[str, Any] = {}
        # What a block still has to save when someone clicks Next. Returns False to stay on the step (after saying why).
        self.before_next: list[Callable[[], Awaitable[bool]]] = []
        self.waiting_shown = False
        self.looking_for: list[str] = []  # the reported images to search for
        self.searches: list[Callable[[], Awaitable[None]]] = []  # redrawn when the archives to look in change
        self.drawn = asyncio.Event()  # before_next is complete only once every block is drawn
        # Going through steps again after an earlier one changed
        self.i = self.wf.steps.index(step)
        self.standing = standing(self.wf, g)
        self.arriving = True  # until the step is drawn the first time: only then are searches run again without a click
        self.news: dict[str, str] = {}  # what the change means for this step, by block or search
        self.runs: dict[str, Callable[..., Awaitable[bool]]] = {}  # search -> how to run it again
        self.progress: list[Callable[[], None]] = []  # redraws what shows where things stand: the list of steps and the notice on top

    @property
    def state(self) -> dict:
        return self.g["state"]

    @property
    def evidence(self) -> list[int]:
        ids = {a["id"] for a in self.archives}
        return [i for i in self.state.get("evidence") or [] if i in ids]

    def role(self, name: str) -> list[int]:
        ids = {a["id"] for a in (self.everywhere if name == "compare" else self.archives)}
        return [i for i in self.state.get(name) or [] if i in ids]

    @property
    def scope(self) -> dict:
        return {"kind": "case", "id": self.cid, "archives": self.evidence}

    @property
    def tag(self) -> dict:
        return {"id": self.id, "step": self.step.key}

    async def load(self) -> None:
        self.archives = [a for a in await api.get("/archives", case_id=self.cid) if a["kind"] != "derived"]
        # some steps can look in any archive, not only this case's
        self.everywhere = [a for a in await api.get("/archives") if a["kind"] != "derived"] if self.wf.key == "altered" else self.archives
        self.settings = {s["key"]: s["value"] for s in await api.get("/settings")}

    async def save(self, mark: str | None = None, change: dict | None = None, **state: Any) -> None:
        """mark: "known" or "tags", when this step changed what the later ones build on outside of its own state.
        change: what it takes to undo that."""
        self.g = await api.patch(f"/guides/{self.id}", {"state": state, "mark": mark, "change": change})
        self.show_progress()

    def undo_button(self) -> None:
        """Takes back the latest change, and says which one that is. Offered until something is run again because of it."""
        last = self.g.get("undo")
        if not last:
            return

        async def go() -> None:
            button.disable()
            await self.drawn.wait()  # clicked while the step was still being drawn
            with self.body.parent_slot:  # undoing redraws the page, and this button with it
                try:
                    r = await api.post(f"/guides/{self.id}/undo", {"id": last["id"]})
                except api.ApiError as e:
                    ui.notify(e.detail, type="warning")
                    return
                for jid in r["stopped"]:
                    unwatch(jid)
                ui.notify(f"Undone: {r['says']}." + (" Your own files aren't touched." if r["files"] else ""), type="positive")
                await self.redraw()

        with ui.row().classes("items-center gap-x-3 gap-y-1"):
            button = ui.button(f"Undo {last['says']}", icon="undo", on_click=go).props("outline no-caps dense").classes("px-3")
            ui.label("This undoes only your latest change. The ones before it stay." if last["earlier"] else
                     "This undoes only that change. The rest of your work stays.").classes("text-sm")

    def show_progress(self) -> None:
        self.standing = standing(self.wf, self.g)
        for draw in self.progress:
            draw()

    @property
    def ahead(self) -> bool:
        """An earlier step has to be gone through again first. What this step shows is from before the change."""
        return self.standing.first is not None and self.i > self.standing.first

    @property
    def added(self) -> list[dict]:
        """The archives added in step 1 since this step was done."""
        was = (self.state.get("based") or {}).get(self.step.key) if self.step.key in self.g["done"] else None
        return [] if was is None else [a for a in self.archives if a["id"] in self.evidence and str(a["id"]) not in (was.get("evidence") or {})]

    @property
    def added_names(self) -> str:
        return first_few([f"“{a['label']}”" for a in self.added], 3)

    async def new_results(self, key: str, rows: list[dict], one: str = "new match", many: str = "new matches") -> set[str]:
        """What a search found that it hadn't before the change it was run again for."""
        old = (self.state.get("prev") or {}).get(key)
        if not old:
            return set()
        try:
            new = {r["sha256"] for r in rows} - {r["sha256"] for r in await results({"id": old})}
        except api.ApiError:  # that search was deleted
            return set()
        if new:
            self.news[key] = plural(len(new), one, many) + "."
            ui.label(plural(len(new), one, many) + " since the last search").classes("text-sm font-semibold")
        return new

    async def up_to_date(self) -> bool:
        """Before Next: a search whose results are out of date is run again, or kept as it is on purpose. False: stay on this step."""
        self.g = await api.get(f"/guides/{self.id}")
        for key in [SEARCH[b] for b in self.step.blocks if b in SEARCH]:
            why = self.g["outdated"].get(key)
            if not why:
                continue
            if key not in self.runs:  # there's nothing left to search, so the old results don't count anymore
                await self.save(**{key: None})
                continue
            with page_dialog() as dlg, ui.card().classes("w-[520px] max-w-[95vw]"):
                ui.label("Search again first?").classes("text-xl font-bold")
                ui.label(f"These results are from before {in_words(why)}.")
                ui.label("If you go on without searching again, the report will say so.").classes("text-sm rb-muted")
                with ui.row().classes("w-full justify-end"):
                    ui.button("Go on without", on_click=lambda: dlg.submit("keep")).props("flat no-caps")
                    ui.button("Search again", on_click=lambda: dlg.submit("run")).props("no-caps").classes("rb-primary")
            choice = await dlg
            if choice == "run":
                await self.runs[key](update=True)
            if choice != "keep":
                return False
            self.g = await api.patch(f"/guides/{self.id}", {"keep": [key]})
        return True

    @property
    def tags(self) -> list[int]:
        """The tags given to files in this workflow. Earlier workflows saved one series instead."""
        return self.state.get("tags") or ([self.state["series"]["tag_id"]] if self.state.get("series") else [])

    async def use_tag(self, tag_id: int, new: list[str]) -> None:
        here = {"mark": "tags", "change": {"tagged": {"id": tag_id, "files": new}}} if "series" in self.step.blocks else {}
        await self.save(**here, tags=[t for t in self.tags if t != tag_id] + [tag_id])  # the last one used is offered first
        await self.redraw()

    async def redraw(self) -> None:
        if not self.arriving:
            self.g = await api.get(f"/guides/{self.id}")
            self.standing = standing(self.wf, self.g)
        await self.load()
        if self.body is None or self.body.is_deleted:
            return
        self.drawn.clear()
        self.body.clear()
        self.before_next, self.searches, self.waiting_shown, self.news, self.runs = [], [], False, {}, {}
        try:
            with self.body:
                for name in self.step.blocks:
                    await BLOCKS[name](self)
        finally:
            self.arriving = False
            self.drawn.set()
        self.show_progress()

    async def facts(self) -> dict:
        return await api.post(f"/cases/{self.cid}/facts", {"archives": self.evidence})

    async def files(self, **kw: Any) -> list[dict]:
        return await api.post(f"/cases/{self.cid}/files", {"archives": self.evidence, **kw})

    def review_url(self, r: dict, **extra: Any) -> str:
        q = f"?guide={self.id}&step={self.step.key}&blur=1" + "".join(f"&{k}={v}" for k, v in extra.items())
        return f"/review/session/{r['session_id']}{q}"


def authorized(g: dict) -> bool:
    """Confirmed for every file: files added later have to be confirmed too."""
    a = g["state"].get("authorized")
    return bool(a) and set(g["state"].get("evidence") or []) <= set(a.get("archives") or [])


def locked(g: dict, wf: Workflow, i: int) -> bool:
    """Steps after "Confirm that you may view the files" stay closed until that is confirmed. A report made before still opens."""
    gate = next((n for n, s in enumerate(wf.steps) if "authorize" in s.blocks), None)
    if gate is None or i <= gate or authorized(g):
        return False
    return not (i == len(wf.steps) - 1 and g["state"].get("authorized") and g["state"].get("report_job"))


@ui.page("/guide/{gid}")
async def guide_page(gid: int, step: str | None = None) -> None:
    try:
        g = await api.get(f"/guides/{gid}")
    except api.ApiError:
        col = await frame("guides", "This workflow isn't here anymore", "It may have been removed, or its case was deleted.", guided=True)
        with col:
            ui.link("Back to the start", "/")
        return
    wf = WORKFLOWS[g["workflow"]]
    keys = [s.key for s in wf.steps]
    i = keys.index(step) if step in keys else place(g, wf)
    if locked(g, wf, i):
        i = next(n for n, s in enumerate(wf.steps) if "authorize" in s.blocks)
    if g["step"] != keys[i]:
        g = await api.patch(f"/guides/{gid}", {"step": keys[i]})
    set_active_case(g["case_id"])  # so the workspace opens on the same case
    s = wf.steps[i]
    ctx = Guide(g, s)
    await ctx.load()
    col = await frame("guides", guided=True)
    break_reminder(int(ctx.settings.get("break_minutes") or 0))

    async def go(n: int, done: bool = False) -> None:
        if done:
            await ctx.drawn.wait()  # a quick click must not skip what the step still has to check or save
            for save in list(ctx.before_next):
                if not await save():
                    return
            if not await ctx.up_to_date():
                return
            # what these found counts as seen now; the matches of one step are looked at in the next
            mine = {SEARCH[b] for b in s.blocks if b in SEARCH and b != "match"} | ({"match_job"} if "check" in s.blocks else set())
            # a change made in an earlier step has been gone through here, so it's no longer something to undo with one click
            undo = ctx.state.get("undo") or []
            past = max((n for n, u in enumerate(undo) if u["step"] in keys[:i]), default=-1)
            await api.patch(f"/guides/{gid}", {"done": {s.key: datetime.now().astimezone().isoformat(timespec="seconds")},
                                               "state": {"prev": {k: v for k, v in (ctx.state.get("prev") or {}).items() if k not in mine},
                                                         **({"undo": undo[past + 1:]} if past >= 0 else {})}})
        if n >= len(wf.steps):
            await api.patch(f"/guides/{gid}", {"finished": True})
            ui.navigate.to("/")
            return
        ui.navigate.to(f"/guide/{gid}?step={keys[n]}")

    last = i == len(wf.steps) - 1

    def draw_steps() -> None:
        if steps_box.is_deleted:
            return
        steps_box.clear()
        with steps_box:
            ui.label(f"STEP {i + 1} OF {len(wf.steps)}").classes("text-xs font-bold rb-muted px-2")
            for n, st in enumerate(wf.steps):
                shut, again = locked(ctx.g, wf, n), n in ctx.standing.stale or (n == len(wf.steps) - 1 and ctx.g["report_old"])
                done = st.key in ctx.g["done"] and not again
                cls = "bg-slate-100 font-bold" if n == i else ""
                with ui.row().classes(f"w-full items-center gap-2 no-wrap rounded-lg px-2 py-2 {cls} " + (
                        "opacity-50" if shut else "cursor-pointer hover:bg-slate-50")) as item:
                    ui.icon("check_circle" if done else ("lock" if shut else ("radio_button_checked" if n == i else "radio_button_unchecked"))).classes(
                        "text-xl " + ("text-green-600" if done else ("text-[#881c1c]" if n == i else "text-slate-400")))
                    ui.label(st.title).classes("text-sm leading-tight")
                if not shut:
                    item.on("click", lambda n=n: go(n))

    def draw_notice() -> None:
        """What changed in an earlier step, and what that means here."""
        if notice.is_deleted:
            return
        notice.clear()
        now, first = ctx.standing, ctx.standing.first
        # (a step whose own search is out of date says so next to that search)
        needed = first is not None and not (i == first and (last or i not in now.drift or not ctx.drawn.is_set()))
        notice.set_visibility(needed)
        if first is None or not needed:
            return
        with notice:
            if i < first:
                note(f"{sentence(in_words(now.why))}. Go through {steps_in_words(list(now.stale))} again to take this into account. "
                     "Your categories, tags and notes are kept.", "update", "amber", ctx.undo_button)
            elif i == first:
                note(f"{sentence(in_words(now.drift[i]))} since you did this step. " + (
                    " ".join(ctx.news.values()) or "Nothing new here. Click Next to go on."), "update", "amber", ctx.undo_button)
            else:
                note((f"What you see here is from before {in_words(now.stale[i])}." if i in now.stale else
                      f"{sentence(in_words(now.why))}, so an earlier step comes first.") + f" Continue from step {first + 1} to take this into account.", "update", "amber", ctx.undo_button)

    def draw_buttons() -> None:
        # (shown and hidden, never made anew: a change may be saved while one of them is being clicked)
        if ahead.is_deleted:
            return
        ahead.text = f"Continue from step {(ctx.standing.first or 0) + 1}"
        ahead.set_visibility(ctx.ahead)
        forward.set_visibility(not ctx.ahead)
        skip.set_visibility(not ctx.ahead and not last and "authorize" not in s.blocks and i not in ctx.standing.stale)

    with col:
        with ui.row().classes("w-full items-center gap-2"):
            with ui.column().classes("gap-0 grow"):
                ui.label(wf.title).classes("text-2xl font-bold text-slate-800")
                with ui.row().classes("items-center gap-2"):
                    ui.label(f"Case {g['case_number']}" + (f" · {ctx.state['owner']}" if ctx.state.get("owner") else "")).classes("rb-muted")
                    if i == 0 and not g["finished_at"]:
                        ui.button("Change case", icon="edit", on_click=lambda: change_case(ctx)).props("flat dense no-caps size=sm")
            ui.button("Hand over", icon="group", on_click=lambda: hand_over(ctx)).props("flat no-caps").tooltip("Leave a note for a colleague")
            ui.button("Open in the workspace", icon="dashboard_customize", on_click=lambda: ui.navigate.to(f"/cases/{g['case_id']}")).props(
                "flat no-caps").tooltip("Every tool, on this same case. Your place here is kept.")
        if g["finished_at"]:
            note(f"You finished this {ago(g['finished_at'])}. You can still change anything. If you do, RescueBox shows which steps to go through again.", "task_alt", "green")
        for n in (ctx.state.get("notes") or [])[-1:]:
            note(f"Note from {n.get('by') or 'a colleague'} ({str(n['at'])[:10]}): {n['text']}", "sticky_note_2", "green")
        with ui.row().classes("w-full gap-6 items-start no-wrap"):
            steps_box = ui.column().classes("w-72 shrink-0 gap-1 rb-card p-3").style("position: sticky; top: 72px")
            with ui.column().classes("grow min-w-0 gap-4"):
                notice = ui.column().classes("w-full")
                with card(), ui.column().classes("w-full gap-2"):
                    ui.label(f"{i + 1}. {s.title}").classes("text-2xl font-bold")
                    ui.label(s.what)
                    with ui.row().classes("items-start gap-2 no-wrap rb-muted"):
                        ui.icon("lightbulb").classes("text-lg mt-0.5")
                        ui.label(s.why).classes("text-sm")
                    for text in s.limits:
                        note(text, "construction")
                ctx.body = ui.column().classes("w-full gap-4")
                with ui.row().classes("w-full items-center"):
                    if i:
                        ui.button("Back", icon="arrow_back", on_click=lambda: go(i - 1)).props("flat no-caps")
                    ui.space()
                    ahead = ui.button(icon="arrow_forward", on_click=lambda: go(ctx.standing.first or 0)).props("no-caps").classes("rb-primary")
                    skip = ui.button("Skip for now", on_click=lambda: go(i + 1)).props("flat no-caps")
                    forward = ui.button("Finish" if last else "Next", icon=None if last else "arrow_forward", on_click=lambda: go(i + 1, done=True)).props(
                        "no-caps").classes("rb-primary")
    ctx.progress = [draw_steps, draw_notice, draw_buttons]
    ctx.show_progress()
    await ctx.redraw()


def hand_over(ctx: Guide) -> None:
    with page_dialog() as dlg, ui.card().classes("w-[560px] max-w-[95vw]"):
        ui.label("Hand this over to a colleague").classes("text-xl font-bold")
        ui.label("Your colleague opens RescueBox on this computer, chooses this case under “Pick up where you left off”, and sees your note.").classes("text-sm rb-muted")
        by = ui.input("Your name", value=ctx.state.get("owner") or "").props("outlined").classes("w-full")
        to = ui.input("Who is taking over").props("outlined").classes("w-full")
        text = ui.textarea("What should they know?").props("outlined autogrow").classes("w-full")

        async def go() -> None:
            if not (text.value or "").strip() and not (to.value or "").strip():
                ui.notify("Write a note or a name", type="warning")
                return
            notes = list(ctx.state.get("notes") or [])
            if (text.value or "").strip():
                notes.append({"by": by.value, "text": text.value.strip(), "at": datetime.now().astimezone().isoformat(timespec="seconds")})
            await ctx.save(notes=notes, **({"owner": to.value.strip()} if (to.value or "").strip() else {}))
            dlg.close()
            ui.navigate.reload()

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat no-caps")
            ui.button("Hand over", on_click=go).props("no-caps").classes("rb-primary")
    dlg.open()


# ---------------------------------------------------------------------------
# Shared pieces of the blocks
# ---------------------------------------------------------------------------
def title(text: str) -> None:
    ui.label(text).classes("text-lg font-bold")


def import_progress(ctx: Guide, a: dict) -> None:
    """The progress of files that are being added, wherever that was started. The step is drawn again when it ends."""
    async def done(_j: dict) -> None:
        await ctx.redraw()

    StatusLine(a["import_job"], done, reveal=False)


def finish_button(ctx: Guide, a: dict) -> None:
    """For files whose import was canceled, failed or was interrupted."""
    async def go() -> None:
        button.disable()
        try:
            r = await api.post(f"/archives/{a['id']}/resume", {"case_id": ctx.cid, "guide": ctx.tag})
        except api.ApiError as e:
            ui.notify(e.detail, type="warning")
            if e.status == 404:
                button.enable()
                return
        else:
            if str(a["id"]) in (imports := ctx.state.get("imports") or {}):  # added in this workflow
                await ctx.save(imports={**imports, str(a["id"]): r["job_id"]})
        await ctx.redraw()

    button = ui.button("Finish adding", icon="play_arrow", on_click=go).props("outline no-caps dense").classes("px-3 self-start")


def need_files(ctx: Guide) -> bool:
    if ctx.evidence:
        if ctx.waiting_shown:  # once per step, and the step updates itself when they're done
            return False
        ctx.waiting_shown = True
        mine = [a for a in ctx.archives if a["id"] in ctx.evidence]
        if adding := [a for a in mine if a.get("import_job")]:
            note("RescueBox is still processing files, so these numbers can still change.", "hourglass_top")
            for a in adding:
                import_progress(ctx, a)
        for a in mine:
            if a["status"] == "failed":
                note(f"“{a['label']}” wasn't fully added, so results can be missing.", "warning", "amber", under=lambda a=a: finish_button(ctx, a))
        return False
    with card():
        ui.label("There are no files to work on yet.").classes("font-semibold")
        ui.link("Go to the first step to add some", f"/guide/{ctx.id}?step={ctx.wf.steps[0].key}")
    return True


def tagged(r: dict) -> str:
    names = [t if isinstance(t, str) else t["name"] for t in r.get("tags") or []]
    return "Tagged " + first_few([f"“{n}”" for n in names], 8) if names else ""


def first_few(items: list[str], n: int) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


async def tag_files(ctx: Guide, shas: list[str]) -> None:
    """Ask for a tag and give it to these files. The workflow remembers the tag, and the step shows it."""
    await tag_dialog(sorted(shas), tag=next(reversed(ctx.tags), None), on_tag=ctx.use_tag)


def review_button(ctx: Guide, text: str, name: str, job: dict | None, mode: str = "image", verdicts: bool = True, shas: list[str] | None = None,
                  flat: bool = False, **options: Any) -> None:
    """Opens results in Review, the one place where files are looked at, categorized and tagged. The options are those of
    review.session_for_results; its Back button returns to this step. shas: these files
    instead of all the job's results."""
    async def go() -> None:
        try:
            r = await api.post("/review/results", {"case_id": ctx.cid, "job_id": job["id"] if job else None, "shas": shas, "mode": mode, "verdicts": verdicts,
                                                   "options": {"title": name, **options}})
        except api.ApiError as e:
            ui.notify(e.detail, type="warning")
            return
        ui.navigate.to(ctx.review_url(r))

    ui.button(text, icon="photo_library" if mode == "image" else "forum", on_click=go).props("no-caps" + (" outline" if flat else "")).classes("self-start" if flat else "rb-primary self-start")


async def tags_given(ctx: Guide, shas: set[str]) -> None:
    """Which of this workflow's tags these files have, so the step shows what was done in Review."""
    for t in await tags_used(ctx):
        n = len(shas & set(t["files"]))
        if n:
            ui.label(f"Tagged “{t['name']}”: {n:,} of {plural(len(shas), 'file')}").classes("text-sm")


def tag_picked(ctx: Guide, key: str, files: dict[str, str]) -> Callable[[], None]:
    """For passages and details, whose ticks choose what goes in the report: a button that tags the files the ticked ones are in.
    files: id → file. Returns what to call after a tick changes."""
    def shas() -> list[str]:
        return list({files[p["id"]] for p in ctx.state.get(key) or [] if p["id"] in files})

    button = ui.button(icon="sell", on_click=lambda: tag_files(ctx, shas())).props("outline no-caps").classes("self-start")

    def count() -> None:
        n = len(shas())
        button.text = "Tag the files the ticked ones are in" + (f" ({n:,})" if n else "")
        button.set_enabled(n > 0)

    count()
    return count


def picture(sha: str, kind: str = "image", height: int = 150) -> None:
    if kind != "image":
        raw(f'<div class="rb-tile"><img src="{api.thumb(sha)}" style="height:{height}px"></div>')
        return
    picture_src(api.thumb(sha), height)


def picture_src(src: str, height: int) -> None:
    el = raw(f'<div class="rb-tile" title="Click to show or hide"><img src="{src}" class="rb-blur" style="height:{height}px" loading="lazy"></div>')
    el.on("click", js_handler="(e) => { const i = e.currentTarget.querySelector('img'); i.classList.toggle('rb-blur'); }")


async def job_area(ctx: Guide, key: str, button: str, start: Callable[[], Awaitable[dict]], show: Callable[[dict], Awaitable[None]],
                   plan: Callable[[], Awaitable[dict]] | None = None, again: str = "Search again", auto: bool = False,
                   after: Callable[[], Awaitable[None]] | None = None) -> None:
    """A job started from a step: a button with a time estimate, then one line of progress, then the result in place.
    The job is saved with the guide, so coming back shows it again. auto: start it without a click the first time.
    after: awaited when it finishes, instead of showing the result here.

    When something it rests on has changed, it's run again on arriving at the step if that's quick. Otherwise the old result stays,
    with a button and the time it takes."""
    box = ui.column().classes("w-full gap-3")

    async def run(update: bool = False) -> bool:
        old, prev = ctx.state.get(key), dict(ctx.state.get("prev") or {})
        try:
            r = await start()
        except api.ApiError as e:
            ui.notify(e.detail, type="warning")
            return False
        if update and old:
            prev.setdefault(key, old)
        else:
            prev.pop(key, None)
        await ctx.save(**{key: r["job_id"], "prev": prev})
        await draw()
        return True

    def takes(p: dict | None) -> float:
        return ((p or {}).get("prep_eta_s") or (p or {}).get("total_eta_s") or 0) + 5

    def cant(p: dict | None) -> bool:
        if p and p.get("unavailable"):
            note("This can't run on this computer yet: " + "; ".join(u["reason"] for u in p["unavailable"]), "error", "red")
            return True
        return False

    async def draw(arriving: bool = False) -> None:
        box.clear()
        ctx.news.pop(key, None)
        j = None
        if ctx.state.get(key):
            try:
                j = await api.get(f"/jobs/{ctx.state[key]}")
            except api.ApiError:
                j = None
        why = ctx.g["outdated"].get(key)
        with box:
            if j and j["status"] in ACTIVE:
                async def finished(_j: dict) -> None:
                    if after:
                        await after()
                        return
                    ctx.g = await api.get(f"/guides/{ctx.id}")
                    await draw()
                    ctx.show_progress()

                if (ctx.state.get("prev") or {}).get(key):
                    ctx.news[key] = "RescueBox is searching again."
                StatusLine(j["id"], finished, reveal=False)
                ui.label("You can leave this page. RescueBox tells you when it's done.").classes("text-sm rb-muted")
                return
            if j and j["status"] == "succeeded":
                if ctx.ahead:  # an earlier step comes first, so searching again now would be too soon
                    await show(j)
                    return
                if why:
                    p = await plan() if plan else None
                    if arriving and takes(p) <= QUICK_S and not (p or {}).get("unavailable") and await run(update=True):
                        return
                    note(f"These results are from before {in_words(why)}.", "update", "amber")
                    if not cant(p):
                        with ui.row().classes("items-center gap-3"):
                            ui.button("Search again", icon="refresh", on_click=lambda: run(update=True)).props("no-caps").classes("rb-primary")
                            if p:
                                ui.label(f"Takes about {fmt_eta(takes(p))}").classes("text-sm rb-muted")
                    if ctx.i not in ctx.standing.drift:  # otherwise the notice on top offers it
                        ctx.undo_button()
                    ctx.news[key] = "The search below needs to run again."
                    await show(j)
                    return
                await show(j)
                ui.button(again, icon="refresh", on_click=run).props("flat no-caps").classes("self-start")
                return
            if j:
                note("That didn't finish" + (f": {(j.get('error') or '').splitlines()[0][:200]}" if j.get("error") else ".") + " You can try again.", "error", "red")
            p = await plan() if plan else None
            if cant(p):
                return
            with ui.row().classes("items-center gap-3"):
                ui.button(button, icon="play_arrow", on_click=lambda: run(update=bool((ctx.state.get("prev") or {}).get(key)))).props("no-caps").classes("rb-primary")
                if p:
                    ui.label(f"Takes about {fmt_eta(takes(p))}").classes("text-sm rb-muted")

    ctx.runs[key] = run
    await draw(arriving=ctx.arriving)
    if auto and not ctx.state.get(key) and not ctx.ahead:
        await run()


def tool_job(ctx: Guide, tool: str, scope: dict, params: dict) -> dict[str, Callable]:
    """start and plan for job_area, for a search."""
    async def start() -> dict:
        return await api.post("/jobs", {"type": "tool", "tool": tool, "scope": scope, "params": params, "case_id": ctx.cid, "guide": ctx.tag})

    async def plan() -> dict:
        return await api.post(f"/tools/{tool}/plan", {"scope": scope, "params": params})

    return {"start": start, "plan": plan}


async def results(j: dict) -> list[dict]:
    rows = (await api.get(f"/jobs/{j['id']}/results", limit=10000))["rows"]
    for r in rows:
        r["name"] = (r.get("rel_path") or r["sha256"]).split("/")[-1]
    return rows


# ---------------------------------------------------------------------------
# Adding evidence
# ---------------------------------------------------------------------------
def unreadable(path: str) -> str | None:
    ext = PurePath(path.rstrip("/")).suffix.lower()
    return next((why for exts, why in CANT_OPEN.items() if ext in exts), None)


def adder(ctx: Guide, role: str, folder_label: str = "Choose a folder or drive", phone: bool = True) -> None:
    """Choosing a folder or a phone extraction adds it straight away, or says plainly why RescueBox can't read it."""
    lock = asyncio.Lock()
    with ui.row().classes("gap-2"):
        ui.button(folder_label, icon="folder_open", on_click=lambda: browse(picked, "dir")).props("no-caps").classes("rb-primary")
        if phone:
            ui.button("Choose a phone extraction (.ufdr)", icon="smartphone", on_click=lambda: browse(picked, "file")).props("outline no-caps")
    with ui.row().classes("w-full items-center gap-2 no-wrap"):
        typed = ui.input("…or type its location").props("outlined dense").classes("grow")
        ui.button("Add", on_click=lambda: picked(typed.value)).props("flat no-caps")
        typed.on("keydown.enter", lambda: picked(typed.value))
    out = ui.column().classes("w-full gap-2")

    def refuse(why: str) -> bool:
        out.clear()
        with out:
            note(why, "block", "red")
        return False

    async def add(path: str) -> bool:
        path = (path or "").strip()
        async with lock:  # a click on Next while a folder is being added waits for it
            if typed.is_deleted or not path:
                return True
            out.clear()
            if any(a["id"] in ctx.role(role) and a["source_path"] and PurePath(a["source_path"]) == PurePath(path) for a in ctx.archives):
                ui.notify("That's already added", type="info")
                typed.value = ""
                return True
            if why := unreadable(path):
                return refuse(why)
            with out, ui.row().classes("items-center gap-2"):
                ui.spinner(size="sm")
                ui.label("Checking the files…").classes("text-sm rb-muted")
            kind = "ufdr" if path.lower().endswith(".ufdr") else "folder"
            try:
                p = await api.get("/imports/preview", kind=kind, path=path)
            except api.ApiError as e:
                return refuse("RescueBox can't find that folder. If you chose a single file, choose the folder it's in." if e.status == 404
                              else f"RescueBox can't read this file. It may be damaged or incomplete. ({e.detail})")
            if not p["n_files"]:
                return refuse("There are no files in it.")
            if back := await api.post(f"/guides/{ctx.id}/put-back", {"path": path}):  # taken out by an undo before, and nothing in it has changed
                await use(back)
                return True
            label = p["default_label"]
            body = {"kind": kind, "path": path, "case_id": ctx.cid, "guide": ctx.tag, "options": {"md5": True, "pdq": True, "semantic": True}}
            for attempt in (label, f"{label} ({ctx.g['case_number']})", f"{label} ({ctx.g['case_number']}, {datetime.now():%H:%M:%S})"):
                try:
                    r = await api.post("/imports", {**body, "label": attempt})
                    break
                except api.ApiError as e:
                    if e.status != 409:
                        return refuse(e.detail)
            else:
                return refuse("RescueBox already has files under that name. Rename the folder, then choose it again.")
            watch(r["job_id"], inline=True)
            await use(r)
            return True

    async def use(r: dict) -> None:
        also = {}
        if role == "evidence" and ctx.state.get("compare") is not None:  # this case's own files are looked in unless they're unticked
            also["compare"] = [*ctx.state["compare"], r["archive_id"]]
        await ctx.save(**{role: [*(ctx.state.get(role) or []), r["archive_id"]], **also,
                          "imports": {**(ctx.state.get("imports") or {}), str(r["archive_id"]): r["job_id"]}})
        await ctx.redraw()

    def picked(path: str) -> None:
        typed.value = path
        with ctx.body.parent_slot:  # adding redraws the step; the timer must outlive what it replaces
            ui.timer(0.01, lambda: add(path), once=True)

    ctx.before_next.append(lambda: add("" if typed.is_deleted else typed.value))


def archive_rows(ctx: Guide, role: str, choose: bool = True, rows: list[dict] | None = None, changed: Callable[[], Awaitable[None]] | None = None) -> None:
    """The case's archives, with which of them this step uses, and the progress of any still being added.
    rows: list these instead, whatever else they're used for. changed: called after a tick changes."""
    others = {i for r in ("evidence", "reported", "compare") if r != role for i in ctx.role(r)} if rows is None else set()
    mine = ctx.role(role)
    for a in ctx.archives if rows is None else rows:
        if (a["id"] in others and a["id"] not in mine) or (a["id"] not in mine and not choose):
            continue
        with ui.row().classes("rb-card w-full items-center px-4 py-2 gap-3 no-wrap"):
            async def toggle(e, a=a) -> None:
                ids = [i for i in ctx.role(role) if i != a["id"]] + ([a["id"]] if e.value else [])
                await ctx.save(**{role: sorted(ids)})
                if changed:
                    await changed()

            if choose:
                ui.checkbox(value=a["id"] in mine, on_change=toggle).props("dense").tooltip("Use this in the workflow")
            ui.icon("smartphone" if a["kind"] == "ufdr" else "folder").classes("text-2xl text-[#881c1c]")
            with ui.column().classes("gap-0 grow"):
                ui.label(a["label"]).classes("font-semibold")
                ui.label(plural(a["n_files"], "file") + (f" ({kinds_text(a['by_kind'])})" if a["by_kind"] else "")
                         if a["status"] == "ready" else "Not fully added" if a["status"] == "failed" else "Being added…").classes("text-sm rb-muted")
                if a not in ctx.archives:
                    ui.label(f"Case {a['cases']}" if a["cases"] else "Not in a case").classes("text-sm rb-muted")
            if a["status"] == "ready":
                ui.icon("check_circle").classes("text-green-600 text-xl").tooltip("Ready")
            elif a["status"] == "failed":
                finish_button(ctx, a)
        if a.get("import_job"):
            import_progress(ctx, a)


async def b_evidence(ctx: Guide, required: bool = True) -> None:
    if ctx.archives:
        with ui.column().classes("w-full gap-2"):
            title("Files in this case")
            if ctx.wf.key == "altered":
                ui.label("Every picture in the ticked folders and devices counts as a reported image. Untick any that don't hold reported images: you can still look through them later.").classes("text-sm")
            archive_rows(ctx, "evidence")
    with card(), ui.column().classes("w-full gap-3"):
        title("Add files" if not ctx.evidence else "Add more files")
        adder(ctx, "evidence")

    async def some() -> bool:
        if required and not ctx.evidence:
            ui.notify("Choose the files first. To go on without them, click “Skip for now”.", type="warning")
            return False
        return True

    ctx.before_next.append(some)


async def b_evidence_optional(ctx: Guide) -> None:
    with ui.expansion("Files in this case" if ctx.evidence else "Add this case's files (optional, used in steps 3 and 4)", icon="folder").classes("w-full rb-card"):
        await b_evidence(ctx, required=False)


async def b_authorize(ctx: Guide) -> None:
    with card(), ui.column().classes("w-full gap-3"):
        ui.label("You may be allowed to view them because, for example:").classes("text-sm")
        with ui.column().classes("gap-1 pl-2"):
            for reason in ("a search warrant covers them", "the platform's staff already viewed them", "the owner consented", "a prosecutor told you that you may"):
                ui.label(f"•  {reason}").classes("text-sm")

        async def keep(e) -> None:
            by = ctx.state.get("owner") or ctx.g.get("investigators") or None
            await ctx.save(authorized={"by": by, "at": datetime.now().astimezone().isoformat(timespec="seconds"), "archives": ctx.state.get("evidence") or []}
                           if e.value else None)

        if ctx.state.get("authorized") and not authorized(ctx.g):
            sure = set(ctx.state["authorized"].get("archives") or [])
            ctx.news["authorize"] = ("You confirmed this before you added " + first_few([f"“{a['label']}”" for a in ctx.archives if a["id"] in ctx.evidence and a["id"] not in sure], 3)
                                     + ". Tick the box again if you may view those files too.")
        box = ui.checkbox("I'm authorized to view the files in this case", value=authorized(ctx.g), on_change=keep).classes("font-semibold")

    async def confirmed() -> bool:
        if not box.value:
            ui.notify("Tick the box to go on", type="warning")
            return False
        if not authorized(ctx.g):  # the tick is still being saved
            await keep(box)
        return True

    ctx.before_next.append(confirmed)


async def b_process(ctx: Guide) -> None:
    ctx.waiting_shown = True  # this block shows the progress itself
    if need_files(ctx):
        return
    busy = False
    for a in ctx.archives:
        if a["id"] not in ctx.evidence:
            continue
        with card():
            if jid := a.get("import_job"):
                busy = True

                async def done(_j: dict) -> None:
                    await ctx.redraw()

                watch(jid)
                JobProgress(jid, done, compact=True)
            else:
                with ui.row().classes("items-center gap-3"):
                    ui.icon("check_circle" if a["status"] == "ready" else "error").classes("text-2xl " + ("text-green-600" if a["status"] == "ready" else "text-red-600"))
                    ui.label(f"{a['label']}: " + (f"ready, {plural(a['n_files'], 'file')}" if a["status"] == "ready" else "this didn't finish."))
                    if a["status"] == "failed":
                        ui.space()
                        finish_button(ctx, a)
    if busy:
        ctx.news["process"] = "RescueBox is still processing files."
        note("You can leave this page and do other work. RescueBox shows a message in the corner when it's done.", "notifications")


# ---------------------------------------------------------------------------
# Review: known material, categories, where files were, new material
# ---------------------------------------------------------------------------
def list_change(r: dict) -> dict:
    """What it takes to undo loading a list of hashes."""
    return {"list": {k: v for k, v in (("name", r["name"]), ("purpose", r["purpose"]), ("new", r["id"]), ("old", r["old"])) if v}}


async def b_known(ctx: Guide) -> None:
    if need_files(ctx):
        return
    f = await ctx.facts()
    sets = await api.get("/hash-sets", purpose="known")
    if sets and ctx.added and (n := (await api.post(f"/cases/{ctx.cid}/facts", {"archives": [a["id"] for a in ctx.added]}))["n_known"]):
        ctx.news["known"] = f"{plural(n, 'file')} in {ctx.added_names} {'matches' if n == 1 else 'match'} a known list."
    with card(), ui.column().classes("w-full gap-3"):
        title("Known material")
        if sets:
            with ui.row().classes("items-baseline gap-2"):
                ui.label(f"{f['n_known']:,}").classes("text-3xl font-bold")
                ui.label(f"of {plural(f['n_files'], 'file')} match a known list and are hidden from review")
            for s in sets:
                with ui.row().classes("w-full items-center gap-2"):
                    ui.icon("fingerprint").classes("text-slate-500")
                    ui.label(f"{s['name']}: {plural(s['n_hashes'], 'hash', 'hashes')}, updated {str(s['updated_at'])[:10]}, "
                             f"{plural(f['known_by_set'].get(s['name'], 0), 'match', 'matches')} here").classes("text-sm grow")

                    async def remove(s=s) -> None:
                        await api.delete(f"/hash-sets/{s['id']}", keep_old=True)
                        ui.notify(f"Removed the list “{s['name']}”")
                        await ctx.save(mark="known", change={"list": {"name": s["name"], "purpose": "known", "old": s["id"]}})
                        await ctx.redraw()

                    ui.button(icon="delete", on_click=remove).props("flat round dense").tooltip("Remove this list for every case")
            if f["n_known"]:
                async def tag_known() -> None:
                    await tag_files(ctx, [r["sha256"] for r in await ctx.files(known=True)])

                ui.button(f"Tag {plural(f['n_known'], 'match', 'matches')}", icon="sell", on_click=tag_known).props("outline no-caps").classes("self-start").tooltip(
                    "Tags the files without opening them")
            ui.label("A match means the file is identical to one on the list. An edited or re-saved copy won't match.").classes("text-sm rb-muted")
        else:
            ui.label("Do you have a list of known files?").classes("font-semibold")
            ui.label("Some agencies have a file of “hashes”: digital fingerprints of images that investigators have already identified. It contains no pictures. With it, "
                     "RescueBox can hide those images so you don't have to look at them again. Your ICAC task force or forensic lab may have one.").classes("text-sm")
            ui.label("If you don't have one, click Next.").classes("text-sm font-semibold")
        with ui.expansion("Load or update a list" if sets else "I have a list", icon="upload_file").classes("w-full"):
            ui.label("Any text, CSV, or JSON file with MD5, SHA-1, or SHA-256 hashes works. To update a list, load the new file under the same name.").classes("text-sm rb-muted")
            name = ui.input("Name of the list").props("outlined dense").classes("w-96")
            path = path_input("File with the hashes", mode="file")

            async def load() -> bool:
                if path.is_deleted or not path.value:
                    return True
                try:
                    r = await api.post("/hash-sets", {"name": name.value or "", "purpose": "known", "path": path.value, "keep_old": True})
                except api.ApiError as e:
                    ui.notify(e.detail, type="warning")
                    return False
                ui.notify(f"{'Updated' if r['updated'] else 'Loaded'} “{r['name']}”: {plural(r['n_hashes'], 'hash', 'hashes')}", type="positive")
                await ctx.save(mark="known", change=list_change(r))
                await ctx.redraw()
                return True

            # loading it here shows the number of matches; Next loads it too
            ui.button("Load the list", on_click=load).props("outline no-caps").classes("mt-2")
            ctx.before_next.append(load)


async def open_review(ctx: Guide, box: ui.element, body: dict, **extra: Any) -> None:
    try:
        r = await api.post("/review/sessions", body)
    except api.ApiError as e:
        ui.notify(e.detail, type="warning")
        return
    if r.get("session_id"):
        ui.navigate.to(ctx.review_url(r, **extra))
        return

    def done(j: dict) -> None:
        s = j.get("result_summary") or {}
        if s.get("session_id"):
            ui.navigate.to(ctx.review_url(s, **extra))

    box.clear()
    with box:
        StatusLine(r["job_id"], done)


async def b_review(ctx: Guide) -> None:
    if need_files(ctx):
        return
    f = await ctx.facts()
    visual = bool(ctx.wf.opts.get("visual_only"))
    left = f["n_unreviewed_visual"] if visual else f["n_unreviewed"]
    if left:
        ctx.news["review"] = f"{plural(left, 'file')} left to review."
    n_new = sum(1 for r in await ctx.files(categories=[1]) if any(t["name"] == NEW_TAG for t in r["tags"]))
    with card(), ui.column().classes("w-full gap-3"):
        title("Review and categorize")
        with ui.row().classes("gap-6"):
            for n, label in ((left, "left to review"), (f["categories"]["1"], "relevant"), (f["categories"]["2"], "need a second look"), (f["categories"]["3"], "not relevant"),
                             (n_new, "tagged new"), (f["n_known"], "known, hidden")):
                with ui.column().classes("gap-0"):
                    ui.label(f"{n:,}").classes("text-3xl font-bold")
                    ui.label(label).classes("text-sm rb-muted")
        show_known = ui.checkbox("Show known material too").props("dense") if f["n_known"] else None
        box = ui.column().classes("w-full")

        async def go() -> None:
            filters = [] if show_known is not None and show_known.value else [{"key": "hide_known"}]
            filters += ([{"key": "visual_only"}] if visual else []) + [{"key": "dedup_pdq"}]
            await open_review(ctx, box, {"scope": ctx.scope, "filters": filters, "stack": True, "mode": "image"}, quick_tag=NEW_TAG.replace(" ", "+"))

        ui.button("Start reviewing" if not f["n_reviewed"] else "Continue reviewing" if left else "Open the review again", icon="rate_review", on_click=go).props("no-caps").classes("rb-primary self-start")
        ui.label("Pictures are blurred until you click one. Press 1 for relevant, 2 for a second look, or 3 for not relevant. RescueBox saves each choice as you go.").classes("text-sm rb-muted")
        ui.label(f"Press 4 instead of 1 if the picture may show a child nobody has identified yet. It's marked relevant and tagged “{NEW_TAG}”, so a victim-identification "
                 "specialist can find it.").classes("text-sm rb-muted")


# ---------------------------------------------------------------------------
# Recordings and conversations
# ---------------------------------------------------------------------------
async def to_text(ctx: Guide, transform: str, key: str, heading: str, count: str, about: str, button: str, again: str, caution: str) -> None:
    """Offers to make text from recordings or documents. Never started without a click: it can take hours."""
    with card(), ui.column().classes("w-full gap-3"):
        title(heading)
        ui.label(count)
        body = {"scope": ctx.scope}
        p = await api.post(f"/transforms/{transform}/plan", body)
        if not p["needs_work"] and not ctx.state.get(key):
            note("These are already turned into text.", "check_circle", "green")
            return
        if not ctx.state.get(key):
            ui.label(about).classes("text-sm")

        async def start() -> dict:
            return await api.post("/jobs", {"type": "transform", "transform": transform, "guide": ctx.tag, **body})

        async def plan() -> dict:
            return p

        if p["needs_work"]:
            ctx.news[transform] = f"Some {'recordings' if transform == 'transcribe_audio' else 'documents'} aren't text yet. Turning them into text is optional."

        async def show(_j: dict) -> None:
            if p["needs_work"]:  # files were added since
                note("Some of these aren't text yet, so they aren't searched.", "info", "amber")
            else:
                note("Done. The text is searched with the conversations.", "check_circle", "green")

        # when it's done, the whole step is drawn again: there's more text for its other parts
        await job_area(ctx, key, button, start, show, plan, again="Turn the rest into text" if p["needs_work"] else again, after=ctx.redraw)
        if transform == "transcribe_audio":  # a guess at what was said; a document's text is copied as it is
            lead(caution)
        else:
            ui.label(caution).classes("text-sm rb-muted")


async def b_transcribe(ctx: Guide) -> None:
    if need_files(ctx):
        return
    f = await ctx.facts()
    n = f["by_kind"].get("audio", 0) + f["by_kind"].get("video", 0)
    if not n:
        with card():
            title("Recordings to text")
            ui.label("There are no recordings or videos here, so there's nothing to do.").classes("rb-muted")
        return
    await to_text(ctx, "transcribe_audio", "transcribe_job", "Recordings to text", plural(n, "recording or video", "recordings and videos"),
                  "This is optional, and it can take hours when there are many. Skip it if you don't need to know what was said.",
                  "Turn them into text", "Check for new recordings",
                  "The text can contain mistakes, especially with noise, slang, or several speakers. Listen to a recording before you quote it.")


async def b_documents(ctx: Guide) -> None:
    """Only shown when there are any: PDFs and Word files can't be searched or read here until their text is taken out."""
    n = (await ctx.facts())["by_kind"].get("document", 0) if ctx.evidence else 0
    if n:
        await to_text(ctx, "extract_text", "documents_job", "Documents to text", f"{plural(n, 'document')}, such as PDF and Word files",
                      "This is optional. Without it, RescueBox can't search these documents.", "Get their text", "Check for new documents",
                      "Scanned pages have no text to take out. Open the original before you quote it.")


async def nothing_to_read(ctx: Guide) -> bool:
    """Says what can't be searched because it isn't text yet, or that there are no conversations at all."""
    f = await ctx.facts()
    left = [plural(n, one, many) for n, one, many in ((f["no_text"].get("recording", 0), "recording or video", "recordings and videos"),
                                                     (f["no_text"].get("document", 0), "document", "documents")) if n]
    if not left and f["n_text"]:
        return False
    step = next((s for s in ctx.wf.steps if "transcribe" in s.blocks), None)
    with card(), ui.column().classes("w-full gap-2"):
        if not f["n_text"]:
            title("There are no conversations to read")
            ui.label("RescueBox found no chats or other text in these files. " + ("" if left else "Click Next to go on."))
        if left:
            ui.label(f"Not searched, because RescueBox hasn't turned {'it' if len(left) == 1 and left[0].startswith('1 ') else 'them'} into text: {' and '.join(left)}.").classes("text-sm")
            if step and step is not ctx.step:
                ui.link(f"Do that in step {ctx.wf.steps.index(step) + 1}", f"/guide/{ctx.id}?step={step.key}").classes("text-sm")
                if not f["n_text"]:
                    ui.label("If you don't need to, click Next.").classes("text-sm")
    return not f["n_text"]


async def save_pick(ctx: Guide, key: str, item: dict, on: bool) -> None:
    """Passages and details chosen for the report. Identified by "id"."""
    rest = [p for p in ctx.state.get(key) or [] if p["id"] != item["id"]]
    await ctx.save(**{key: rest + ([item] if on else [])})


async def b_signs(ctx: Guide) -> None:
    if need_files(ctx) or await nothing_to_read(ctx):
        return
    labels = await api.get("/signs")
    signs = ctx.wf.opts["signs"]

    async def show(j: dict) -> None:
        rows = await results(j)
        n = sum(len(r["payload"]["hits"]) for r in rows)
        if not n:
            ui.label("RescueBox found none of these signs. That doesn't mean there are none, so read the conversations below too.").classes("rb-muted")
            return
        ui.label(f"{plural(n, 'passage')} in {plural(len({r['evidence'] for r in rows}), 'file')}").classes("font-semibold")
        ui.label(f"Chosen for the report: {len(ctx.state.get('passages') or []):,}").classes("text-sm")
        await tags_given(ctx, {r["evidence"] for r in rows})
        new = await ctx.new_results("signs_job", rows, "new file with signs", "new files with signs")
        review_button(ctx, "Review the passages", "Conversations with warning signs", job=j, mode="text", picks="passages", new=[r["evidence"] for r in rows if r["sha256"] in new])
        ui.label("In Review, tick the passages that belong in the report.").classes("text-sm rb-muted")
        lead("RescueBox looks for words and similar phrases. It misses slang, code words, and other languages, and it flags harmless messages.")

    with card(), ui.column().classes("w-full gap-3"):
        title("Search for warning signs")
        ui.label("RescueBox searches chats, documents, and transcripts for messages where someone:").classes("text-sm")
        raw("".join(f'<span class="rb-chip">{escape(labels[k])}</span>' for k in signs))
        await job_area(ctx, "signs_job", "Search the conversations", **tool_job(ctx, "find_signs", ctx.scope, {"signs": signs}), show=show)


async def b_read(ctx: Guide) -> None:
    if not ctx.evidence or not (await ctx.facts())["n_text"]:  # b_signs has said so
        return
    if ctx.added and (n := (await api.post(f"/cases/{ctx.cid}/facts", {"archives": [a["id"] for a in ctx.added]}))["n_text"]):
        ctx.news["read"] = f"{plural(n, 'file')} to read in {ctx.added_names}."
    with card(), ui.column().classes("w-full gap-3"):
        title("Read everything")
        ui.label("Read each chat, document, and transcript in order. Mark the ones that matter as relevant, and press N to add a note.").classes("text-sm")
        box = ui.column().classes("w-full")

        async def go() -> None:
            await open_review(ctx, box, {"scope": ctx.scope, "filters": [{"key": "skip_empty"}], "stack": True, "mode": "text"},
                              vias="Text,Document+text,Transcript")

        ui.button("Open the conversations", icon="forum", on_click=go).props("no-caps outline").classes("self-start")


async def b_details(ctx: Guide) -> None:
    if need_files(ctx):
        return
    rows = await api.post(f"/cases/{ctx.cid}/details", {"archives": ctx.evidence})
    picked = {p["id"] for p in ctx.state.get("details") or []}
    if n := sum(1 for r in rows if r["archive"] in {a["label"] for a in ctx.added}):
        ctx.news["details"] = f"{plural(n, 'detail')} found in {ctx.added_names}."
    with card(), ui.column().classes("w-full gap-3"):
        title(f"Details found in the conversations ({len(rows)})")
        if not rows:
            ui.label("RescueBox found no accounts, numbers, payment details, or threats. Read the conversations to check.").classes("rb-muted")
            return
        ui.label("Select the ones that belong to the offender. Leave out the victim's own.").classes("text-sm")
        recount = tag_picked(ctx, "details", {r["id"]: r["sha256"] for r in rows})
        tags = {f["sha256"]: f for f in await ctx.files(shas=list({r["sha256"] for r in rows}))}

        async def pick(r: dict, on: bool) -> None:
            await save_pick(ctx, "details", r, on)
            recount()

        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(r["label"], []).append(r)
        for label, items in groups.items():
            with ui.expansion(f"{label} ({len(items)})", value=True).classes("w-full").props("dense"):
                for r in items[:100]:
                    with ui.row().classes("w-full items-start gap-2 no-wrap py-1"):
                        ui.checkbox(value=r["id"] in picked, on_change=lambda e, r=r: pick(r, e.value)).props("dense")
                        with ui.column().classes("gap-0 grow"):
                            ui.label(r["value"]).classes("text-sm font-semibold break-all")
                            if r["context"] != r["value"]:
                                ui.label(f"“{r['context']}”").classes("text-sm break-all")
                            ui.label(f"{r['date'] or 'No date in the message'} · {r['file']}" + (" (transcript)" if r["transcript"] else "")
                                     + (f" · {tagged(tags[r['sha256']])}" if tags.get(r["sha256"], {}).get("tags") else "")).classes("text-xs rb-muted")
        lead("RescueBox finds these by their shape, such as an @ before a name. It can miss some, and a number or name may belong to someone else.")


# ---------------------------------------------------------------------------
# Finding reported files
# ---------------------------------------------------------------------------
async def b_reported(ctx: Guide) -> None:
    with card(), ui.column().classes("w-full gap-3"):
        title("I have the files")
        archive_rows(ctx, "reported", choose=False)
        adder(ctx, "reported", "Choose the folder with the reported files", phone=False)
    with card(), ui.column().classes("w-full gap-3"):
        title("I only have the hashes")
        sets = [s for s in await api.get("/hash-sets", purpose="reported") if s["case_id"] == ctx.cid]
        for s in sets:
            note(f"{plural(s['n_hashes'], 'hash', 'hashes')} added.", "fingerprint", "green")
        text = ui.textarea("Paste the hashes here (MD5, SHA-1, or SHA-256)").props("outlined autogrow").classes("w-full font-mono")
        path = path_input("…or choose a file that contains them", mode="file")

        async def load() -> bool:
            if not (text.value or "").strip() and not path.value:
                if ctx.role("reported") or ctx.state.get("hash_set_id"):
                    return True
                ui.notify("Add the reported files or their hashes first. To go on without them, click “Skip for now”.", type="warning")
                return False
            try:
                r = await api.post("/hash-sets", {"name": f"Reported files in {ctx.g['case_number']}", "purpose": "reported", "case_id": ctx.cid,
                                                  "text": text.value or "", "path": path.value or None, "keep_old": True})
            except api.ApiError as e:
                ui.notify(e.detail, type="warning")
                return False
            await ctx.save(change=list_change(r), hash_set_id=r["id"])
            return True

        if sets:
            ui.label("New hashes replace the ones added before.").classes("text-sm rb-muted")
        ctx.before_next.append(load)


async def b_match(ctx: Guide) -> None:
    if need_files(ctx):
        return
    rep, hs = ctx.role("reported"), ctx.state.get("hash_set_id")
    if not rep and not hs:
        with card():
            ui.label("Add the reported files or their hashes in the step before this one.")
        return
    params: dict[str, Any] = {"signals": ["exact", "pdq"] if rep else ["exact"], "hash_set_id": hs}
    if rep:
        params["query_scope"] = {"kind": "case", "id": ctx.cid, "archives": rep}

    async def show(j: dict) -> None:
        rows = await results(j)
        n = sum(1 for r in rows if r["payload"]["signal"] == "exact")
        await ctx.new_results("match_job", rows)
        if rows:
            note(f"{plural(len(rows), 'match', 'matches')}: {plural(n, 'identical copy', 'identical copies')}, {plural(len(rows) - n, 'edited or re-saved copy', 'edited or re-saved copies')}. "
                 "Check them in the next step.", "check_circle", "green")
        else:
            ui.label("RescueBox found no copies on the devices.").classes("font-semibold")
            ui.label("A heavily cropped, rotated, or flipped copy can be missed, and a video is only found if it's identical.").classes("text-sm rb-muted")

    with card(), ui.column().classes("w-full gap-3"):
        title("Search " + plural(len(ctx.evidence), "device"))
        if not rep:
            note("You added only hashes, so RescueBox can find identical copies but not edited ones.")
        await job_area(ctx, "match_job", "Search", **tool_job(ctx, "match_set", ctx.scope, params), show=show)


async def b_check(ctx: Guide) -> None:
    jid = ctx.state.get("match_job")
    j = await api.get(f"/jobs/{jid}") if jid else None
    if not j or j["status"] != "succeeded":
        with card():
            ui.label("Search the devices in the step before this one first." if not j or j["status"] not in ACTIVE else "The search is still running.")
        return
    rows = await results(j)
    files = {f["sha256"]: f for f in await ctx.files(shas=[r["sha256"] for r in rows])}
    with card(), ui.column().classes("w-full gap-3"):
        title(plural(len(files), "match", "matches") + " to check")
        if not files:
            ui.label("There is nothing to check.").classes("rb-muted")
            return
        done = [(f["verdict"] or {}).get("category") for f in files.values()]
        if None in done:
            ctx.news["check"] = f"{plural(done.count(None), 'match', 'matches')} not checked yet."
        ui.label(" · ".join(f"{label}: {done.count(k):,}" for k, label in SAME.items()) + f" · Not checked yet: {done.count(None):,}").classes("text-sm")
        await tags_given(ctx, set(files))
        new = await ctx.new_results("match_job", rows)
        if None in done:
            ctx.news.pop("match_job", None)  # the number not checked yet says more
        review_button(ctx, "Check the matches", "Matches to check", job=j, new=sorted(new), labels={str(k): label for k, label in SAME.items()}, reference={"caption": "Reported"})
        ui.label("Review shows the reported picture next to each match. “Same picture” marks the file as relevant in this case.").classes("text-sm rb-muted")
        lead("“Identical copy” means the two files are exactly the same. “Edited or re-saved copy” means they look almost the same to RescueBox, which can be wrong.")


SAME = {1: "Same picture", 2: "Not sure", 3: "Not a match"}


# ---------------------------------------------------------------------------
# Identifying a child
# ---------------------------------------------------------------------------
async def tags_used(ctx: Guide) -> list[dict]:
    """The tags given in this workflow that still exist and have files."""
    return await api.get("/tags/files", ids=",".join(map(str, ctx.tags))) if ctx.tags else []


def query_picture(qy: dict, height: int = 150) -> None:
    if qy.get("preview"):
        picture_src(qy["preview"], height)
    else:
        picture(qy["sha256"], "image", height)


async def b_query(ctx: Guide) -> None:
    """The one picture the search starts from: a file on the computer, or one already in the case."""
    qy = ctx.state.get("query")
    tags = await api.get("/tags")

    async def use(new: dict) -> bool:
        """Another picture can show the same child or place, or start another search: only the investigator knows. False: nothing changed."""
        if new["sha256"] == (ctx.state.get("query") or {}).get("sha256"):
            return True
        used = await tags_used(ctx)
        if used:
            with page_dialog() as dlg, ui.card().classes("w-[560px] max-w-[95vw]"):
                ui.label("Do the pictures you tagged belong with this one?").classes("text-xl font-bold")
                ui.label("So far you tagged " + first_few([f"“{t['name']}” ({plural(t['n_files'], 'file')})" for t in used], 4) + ".")
                ui.label("If they show the same child or place, keep them in this workflow. If not, leave them out: they keep their tags, but this workflow and its report "
                         "no longer use them.").classes("text-sm rb-muted")
                with ui.row().classes("w-full justify-end"):
                    ui.button("Cancel", on_click=lambda: dlg.submit(None)).props("flat no-caps")
                    ui.button("Leave them out", on_click=lambda: dlg.submit("drop")).props("outline no-caps")
                    ui.button("Keep them", on_click=lambda: dlg.submit("keep")).props("no-caps").classes("rb-primary")
            choice = await dlg
            if choice is None:
                return False
            if choice == "drop":
                await ctx.save(mark="tags", query=new, tags=None, series=None, series_job=None, faces_job=None)
                return True
        await ctx.save(query=new)
        return True

    async def from_path(path: str) -> bool:
        try:
            return await use(await api.post("/query-image", {"path": path.strip()}))
        except api.ApiError as e:
            ui.notify(e.detail, type="warning")
            return False

    async def from_case(f: dict) -> None:
        if await use({"sha256": f["sha256"], "name": f["name"], "md5": f["md5"], "sha1": f["sha1"], "in_rescuebox": True}):
            await ctx.redraw()

    def picked(path: str) -> None:
        async def go() -> None:
            if await from_path(path):
                await ctx.redraw()

        with ctx.body.parent_slot:  # choosing redraws the step; the timer must outlive what it replaces
            ui.timer(0.01, go, once=True)

    with card(), ui.column().classes("w-full gap-3"):
        if qy:
            title("Your picture")
            with ui.row().classes("items-center gap-4 no-wrap"):
                with ui.element("div").classes("w-52 shrink-0"):
                    query_picture(qy)
                with ui.column().classes("gap-1"):
                    ui.label(qy["name"]).classes("font-semibold break-all")
                    ui.label("Click Next to find the closest matches.").classes("text-sm rb-muted")
        else:
            title("Choose a picture from this computer")
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            ui.button("Choose another picture" if qy else "Choose a picture", icon="image", on_click=lambda: browse(picked, "file", exts=IMAGE_EXT)).props(
                "no-caps" + (" outline" if qy else "")).classes("" if qy else "rb-primary")
            typed = ui.input("…or type its location").props("outlined dense").classes("grow")
            typed.on("keydown.enter", lambda: picked(typed.value or ""))
        ui.label("RescueBox only reads it. The picture isn't added to the case.").classes("text-sm rb-muted")

    async def ready() -> bool:
        if not typed.is_deleted and (typed.value or "").strip():
            return await from_path(typed.value)
        if not ctx.state.get("query"):
            ui.notify("Choose a picture first", type="warning")
            return False
        return True

    ctx.before_next.append(ready)
    if not ctx.evidence:
        return
    with ui.expansion("Or choose one from this case", icon="photo_library").classes("w-full rb-card"), ui.column().classes("w-full gap-3"):
        new = next((t for t in tags if t["name"] == NEW_TAG), None)
        lists: dict[str, tuple[str, dict]] = {"new": (f"Tagged “{NEW_TAG}”", {"tag_id": new["id"]})} if new else {}
        lists |= {"relevant": ("Marked relevant", {"categories": [1]}), "all": ("All pictures", {})}
        rows = {k: await ctx.files(kinds=["image"], **kw) for k, (_, kw) in lists.items()}
        src = ui.toggle({k: f"{label} ({len(rows[k]):,})" for k, (label, _) in lists.items()}, value=next((k for k in rows if rows[k]), "all")).props("no-caps")

        @ui.refreshable
        def choices() -> None:
            with ui.element("div").classes("w-full grid gap-3").style("grid-template-columns: repeat(auto-fill, minmax(180px, 1fr))"):
                for f in rows[src.value][:120]:
                    with ui.element("div").classes("rb-card overflow-hidden"):
                        picture(f["sha256"])
                        with ui.column().classes("p-2 gap-1"):
                            ui.label(f["name"]).classes("text-xs font-medium truncate w-full").tooltip(f["name"])
                            ui.button("Use this picture", on_click=lambda f=f: from_case(f)).props("outline dense no-caps size=sm")
            if len(rows[src.value]) > 120:
                ui.label(f"Showing the first 120 of {len(rows[src.value]):,}.").classes("text-sm rb-muted")

        choices()
        src.on_value_change(choices.refresh)


async def b_series(ctx: Guide) -> None:
    qy = ctx.state.get("query")
    if not qy:
        with card():
            ui.label("Choose a picture in step 1 first.")
        return
    used = await tags_used(ctx)

    async def show(j: dict) -> None:
        found = await api.get(f"/jobs/{j['id']}/matches", case_id=ctx.cid)
        wider = bool((j["params"].get("params") or {}).get("query_tags"))
        if wider:
            ui.label("These match the pictures you tagged.").classes("text-sm")
        if same := next((f for f in found if "exact" in f["signals"]), None):
            ui.label("This exact picture is already in RescueBox: " + first_few(same["cases"], 6)).classes("font-semibold")
        n = len(found) - bool(same)
        if not n:
            ui.label("RescueBox found no more pictures like the ones you tagged." if wider else "No other picture on this computer matches yours.").classes("font-semibold")
            if not wider:
                ui.label("The child or place may still appear in a case that isn't in this RescueBox, or in a picture that looks too different.").classes("text-sm rb-muted")
        else:
            ui.label(plural(n, "match", "matches")).classes("font-semibold")
        new = await ctx.new_results("series_job", [f for f in found if "exact" not in f["signals"]])
        if n and not new and ((ctx.state.get("based") or {}).get(ctx.step.key) or {}).get("query") not in (None, qy["sha256"]):
            ctx.news["series_job"] = "The matches below are for the new picture."
        if found:
            ref = {"src": qy["preview"]} if qy.get("preview") else {"sha": qy["sha256"]}
            review_button(ctx, "Review the matches" if n else "Open it in Review", "Closest matches to " + ("the tagged pictures" if wider else qy["name"]), job=j, verdicts=False,
                          reference={"caption": "Your picture", **ref}, new=sorted(new))
            ui.label("In Review, select the ones that belong together, then tag them.").classes("text-sm rb-muted")
        if n:
            lead("These are the pictures that look most like yours. They may show someone or somewhere else. " + FACE_LEAD)

    with card(), ui.column().classes("w-full gap-3"):
        with ui.row().classes("items-center gap-4 no-wrap"):
            with ui.element("div").classes("w-28 shrink-0"):
                query_picture(qy, 80)
            with ui.column().classes("gap-0"):
                title("Closest matches to your picture")
                ui.label(qy["name"]).classes("text-sm rb-muted break-all")
                for t in used:
                    ui.label(f"Tagged “{t['name']}”: {plural(t['n_files'], 'file')}").classes("text-sm")

        async def params() -> dict:
            """From the picture, or from the pictures tagged so far. After a change, the way it was searched last, unless the picture itself is new."""
            by_tags = bool(used)
            if used and ctx.g["outdated"].get("series_job"):
                last = await api.get(f"/jobs/{ctx.state['series_job']}")
                by_tags = ctx.state["basis"]["series_job"].get("query") == qy["sha256"] and bool((last["params"].get("params") or {}).get("query_tags"))
            return {"query_tags": [t["id"] for t in used]} if by_tags else {"query_sha": qy["sha256"]} if qy["in_rescuebox"] else {"query_image": qy["path"]}

        async def job(what: str) -> dict:
            return await tool_job(ctx, "closest_matches", {"kind": "all", "id": 0}, await params())[what]()

        await job_area(ctx, "series_job", "Find the closest matches", lambda: job("start"), show, lambda: job("plan"),
                       again="Search again with the tagged pictures" if used else "Search again", auto=True)


NO_TAGS = "Tag pictures in step 2 first."
FACE_LEAD = "Faces are compared by a computer model. It confuses people who look alike, and it's less reliable with children, whose faces change as they grow."


async def b_faces(ctx: Guide) -> None:
    if need_files(ctx):
        return
    used = await tags_used(ctx)
    with card(), ui.column().classes("w-full gap-3"):
        title("Compare faces")
        if not used:
            ui.label(NO_TAGS)
            return
        ui.label("Looks for the faces in the pictures tagged " + first_few([f"“{t['name']}”" for t in used], 4) + ".").classes("text-sm")
        params = {"query_tags": [t["id"] for t in used], "signals": ["face"], "exclude_query": True}

        async def show(j: dict) -> None:
            rows = await results(j)
            if not rows:
                ui.label("RescueBox found none of these faces in the case's other photos.").classes("rb-muted")
                return
            ui.label(plural(len(rows), "possible link")).classes("font-semibold")
            await tags_given(ctx, {r["sha256"] for r in rows})
            new = await ctx.new_results("faces_job", rows, "new link", "new links")
            review_button(ctx, "Review the photos", "Everyday photos with a similar face", job=j, reference={"caption": "Tagged picture"}, new=sorted(new))
            lead(FACE_LEAD)

        await job_area(ctx, "faces_job", "Search this case's photos", **tool_job(ctx, "match_set", ctx.scope, params), show=show)


CLUES = ["school uniform", "sports team jersey", "street sign", "shop sign or logo", "view from a window", "bedroom with patterned bedding", "license plate"]


async def b_clues(ctx: Guide) -> None:
    if need_files(ctx):
        return
    with card(), ui.column().classes("w-full gap-3"):
        title("Search by what a picture shows")
        query = ui.input("What are you looking for?", value=ctx.state.get("clue") or "").props("outlined").classes("w-full")
        with ui.row().classes("gap-1"):
            for c in CLUES:
                ui.button(c, on_click=lambda c=c: query.set_value(c)).props("outline dense no-caps size=sm")

        async def start() -> dict:
            text = (query.value or "").strip()
            if not text:
                raise api.ApiError(422, "Describe what you're looking for")
            await ctx.save(clue=text)
            return await tool_job(ctx, "search_images", ctx.scope, {"query": text, "top_k": 24})["start"]()

        async def show(j: dict) -> None:
            rows = await results(j)
            ui.label(f"{plural(len(rows), 'picture')} for “{ctx.state.get('clue')}”").classes("font-semibold")
            if rows:
                await tags_given(ctx, {r["sha256"] for r in rows})
                new = await ctx.new_results("clue_job", rows, "new picture", "new pictures")
                review_button(ctx, "Review the pictures", f"Best matches for “{ctx.state.get('clue')}”", job=j, new=sorted(new))
                lead("The closest pictures come first, even when none of them really shows it.")
            else:
                ui.label("No picture came close. Try other words, or describe something simpler.").classes("rb-muted")

        await job_area(ctx, "clue_job", "Search", start, show, tool_job(ctx, "search_images", ctx.scope, {"query": "x"})["plan"])


# ---------------------------------------------------------------------------
# AI-generated or altered images
# ---------------------------------------------------------------------------
async def b_ai_check(ctx: Guide) -> None:
    if need_files(ctx):
        return

    async def show(j: dict) -> None:
        rows = await results(j)
        if not rows:
            ui.label("There were no pictures to check.").classes("rb-muted")
            return
        signs = sum(1 for r in rows if r["payload"]["prediction"] == "likely fake")
        look = [r["sha256"] for r in rows if r["payload"]["prediction"] != "likely real"]
        clear = len(rows) - len(look)
        ui.label(f"{plural(len(rows), 'picture')} checked").classes("font-semibold")
        ui.label(f"Signs of AI generation or editing: {signs:,} · Unclear: {len(rows) - signs - clear:,} · No signs found: {clear:,}").classes("text-sm")
        new = await ctx.new_results("ai_job", rows, "new picture checked", "new pictures checked")
        if look:
            await tags_given(ctx, set(look))
            await choose_images(ctx, "Review the pictures", [r["sha256"] for r in rows], {r["sha256"]: r["payload"]["prediction"] for r in rows}, [], new=sorted(new))
            ui.label("In Review, tick the pictures you want to find related photos of."
                     + (" It leaves out those with no signs until you ask for them. The report lists them all." if clear else "")).classes("text-sm rb-muted")
        else:
            ui.label("There's nothing to review here. The report still lists every picture.").classes("text-sm rb-muted")
        lead("The tool was made for pictures of faces and can be wrong both ways, especially with screenshots and small pictures. Don't accuse or clear anyone because of this score alone.")

    with card(), ui.column().classes("w-full gap-3"):
        title("Check the images")
        await job_area(ctx, "ai_job", "Check them", **tool_job(ctx, "deepfakes", ctx.scope, {"show": "all"}), show=show, again="Check again")


async def choose_images(ctx: Guide, text: str, shas: list[str], found: dict[str, str], picked: list[str], flat: bool = False,
                        new: list[str] | None = None) -> None:
    """Opens Review on the reported images, to tick the ones to search for. Those with no signs are behind a switch there."""
    clear = [s for s in shas if found.get(s) == "likely real"]
    review_button(ctx, text, "Pictures that may be AI-generated or edited" if found else "Reported images", job={"id": ctx.state["ai_job"]} if found else None, shas=shas,
                  tucked={"shas": clear, "label": "with no signs found"}, search={"key": "query_shas", "step": "original", "done": "check" if ctx.step.key == "check" else None}, picked=picked, flat=flat, new=new or [])


async def b_images(ctx: Guide) -> None:
    """The reported images that are searched for: the ones chosen in Review, or else all but those with no signs of AI or editing."""
    if need_files(ctx):
        return
    files = {f["sha256"]: f["name"] for f in await ctx.files(kinds=["image"])}
    found: dict[str, str] = {}
    if ctx.state.get("ai_job"):
        try:
            j = await api.get(f"/jobs/{ctx.state['ai_job']}")
            found = {r["sha256"]: r["payload"]["prediction"] for r in await results(j)} if j["status"] == "succeeded" else {}
        except api.ApiError:
            pass
    chosen = [s for s in ctx.state.get("query_shas") or [] if s in files]
    ctx.looking_for = chosen or [s for s in files if found.get(s) != "likely real"]
    n = len(ctx.looking_for)
    with card(), ui.column().classes("w-full gap-2"):
        if not files:
            title("No images to search for")
            ui.label("There are no pictures in the files you ticked in step 1.").classes("rb-muted")
            return
        title(f"Searching for {plural(n, 'image')}" if n else "No images to search for yet")
        if n:
            ui.label(first_few([files[s] for s in ctx.looking_for], 6)).classes("text-sm break-all")
        why = ("You chose " + ("it" if n == 1 else "these") + " in Review." if chosen else
               "RescueBox found no signs of AI or editing in the reported images. It can miss some, so choose any you still have doubts about." if not n else
               "The reported images with signs of AI or editing, or an unclear result." if found else "All the reported images, because they haven't been checked in step 2.")
        ui.label(why).classes("text-sm rb-muted")
        await choose_images(ctx, "Change" if n else "Choose images", sorted(files, key=lambda s: list(found).index(s) if s in found else len(found)), found, ctx.looking_for, flat=bool(n))


async def b_look_in(ctx: Guide) -> None:
    """Which archives the searches of this step look in, from any case. The present case is chosen to begin with."""
    if not ctx.evidence:
        return  # b_images has said so
    if ctx.state.get("compare") is None:
        await ctx.save(compare=sorted(a["id"] for a in ctx.archives))
    elsewhere = [a for a in ctx.everywhere if a["id"] not in {x["id"] for x in ctx.archives}]

    async def changed() -> None:
        for draw in ctx.searches:
            await draw()

    with card(), ui.column().classes("w-full gap-3"):
        title("Where to look")
        ui.label("In this case").classes("text-sm font-semibold")
        archive_rows(ctx, "compare", rows=ctx.archives, changed=changed)
        if elsewhere:
            with ui.expansion(f"In other cases, or not in a case ({len(elsewhere):,})", icon="folder_shared", value=bool({a["id"] for a in elsewhere} & set(ctx.role("compare")))).classes("w-full"), \
                    ui.column().classes("w-full gap-2"):
                archive_rows(ctx, "compare", rows=elsewhere, changed=changed)
        ui.label("Or add more photos").classes("text-sm font-semibold")
        adder(ctx, "compare", "Choose a folder of photos")


async def b_original(ctx: Guide) -> None:
    await compare_block(ctx, "original_job", "Look for the original photo", "Looks for photos that {each} could have been made from.", "Look for the original",
                        ["exact", "pdq", "semantic"], "RescueBox found no similar photo, and no second copy of these images.", "Possible originals",
                        "An identical copy is the same file kept in another place, not an earlier version. A similar photo may be the original, another photo from the same day, or just look alike. Compare them yourself.")


async def b_person(ctx: Guide) -> None:
    await compare_block(ctx, "person_job", "Find other photos of the same person", "Looks for the faces shown in {each}.", "Find the same person",
                        ["face"], "RescueBox found no other photo of the same person.", "Photos of the same person", FACE_LEAD)


async def compare_block(ctx: Guide, key: str, heading: str, about: str, button: str, signals: list[str], empty: str, name: str, caution: str) -> None:
    """Search the archives chosen in this step for what's in the reported images."""
    if not ctx.evidence:
        return  # b_images has said so
    search = ui.column().classes("w-full")

    async def draw() -> None:
        search.clear()
        with search, card(), ui.column().classes("w-full gap-3"):
            title(heading)
            chosen, n = ctx.role("compare"), len(ctx.looking_for)
            missing = "Choose an image to search for first" if not n else "Tick where to look first" if not chosen else None
            if n:
                ui.label(about.format(each="this image" if n == 1 else f"each of these {n:,} images")).classes("text-sm")
            if missing and not ctx.state.get(key):
                ui.label(missing + ".")
                return
            params = {"query_scope": ctx.scope, "query_shas": sorted(ctx.looking_for), "signals": signals}
            job = tool_job(ctx, "match_set", {"kind": "all", "id": 0, "archives": chosen}, params)

            async def start() -> dict:
                if missing:
                    raise api.ApiError(422, missing)
                return await job["start"]()

            await job_area(ctx, key, button, start, show, job["plan"])

    async def show(j: dict) -> None:
        rows = await results(j)
        labels = {a["id"]: a["label"] for a in ctx.everywhere}
        if where := [labels[i] for i in j["scope"].get("archives") or [] if i in labels]:
            ui.label("Looked in: " + first_few(where, 4)).classes("text-sm rb-muted")
        if not rows:
            ui.label(empty).classes("rb-muted")
            return
        ui.label(plural(len(rows), "match", "matches")).classes("font-semibold")
        await tags_given(ctx, {r["sha256"] for r in rows})
        new = await ctx.new_results(key, rows)
        review_button(ctx, "Review the matches", name, job=j, verdicts=False,
                      reference={"caption": "Reported image"}, new=sorted(new))
        lead(caution)

    ctx.searches.append(draw)
    await draw()


async def b_findings(ctx: Guide) -> None:
    with card(), ui.column().classes("w-full gap-2"):
        title("What did you conclude?")
        hint = "What you know so far (people, places, dates, anything that links the files)" if ctx.wf.key == "victim" else "Your own words, such as who is shown and why you think the image was altered"
        text = ui.textarea(hint, value=ctx.state.get("findings") or (ctx.state.get("series") or {}).get("notes") or "").props("outlined autogrow").classes("w-full")

        async def keep() -> None:
            await ctx.save(findings=text.value or "")
            ui.notify("Saved", position="bottom", timeout=800)

        text.on("blur", keep)
        ui.label("This goes into the report.").classes("text-sm rb-muted")


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------
async def b_report(ctx: Guide) -> None:
    key = ctx.wf.key
    with card(), ui.column().classes("w-full gap-3"):
        title(ctx.wf.result)
        missing = [s for s in ctx.wf.steps[:-1] if s.key not in ctx.g["done"]]
        if ctx.ahead:
            ui.label("You can create a new report once you've gone through the earlier steps again." + (" The last one still opens." if ctx.state.get("report_job") else ""))
        elif missing:
            note("Not marked done yet: " + "; ".join(s.title for s in missing) + ". You can still create the report.", "checklist", "amber")
        if ctx.evidence and key in ("tip", "device"):
            f = await ctx.facts()
            if f["n_unreviewed"]:
                note(f"{plural(f['n_unreviewed'], 'file')} {'has' if f['n_unreviewed'] == 1 else 'have'} no category yet. The report says so.", "pending_actions", "amber")

        async def start() -> dict:
            return await api.post("/jobs", {"type": "export", "exporter": "guide_report", "scope": {"kind": "case", "id": ctx.cid},
                                            "options": {"guide_id": ctx.id}, "guide": ctx.tag})

        async def show(j: dict) -> None:
            path = j["result_summary"]["path"]
            if ctx.g["report_old"] and not ctx.ahead:
                note("You've made changes since this report. Create it again to include them.", "update", "amber")
            note(f"Saved as {PurePath(path).name} ({ago(j['finished_at'])}).", "description", "green")
            with ui.row().classes("gap-2"):
                ui.button("Open the report", icon="open_in_new", on_click=lambda: open_file(path)).props("no-caps").classes("rb-primary")
                ui.button("Show the file", icon="folder_open", on_click=lambda: open_folder(path)).props("outline no-caps")

        if not ctx.ahead or ctx.state.get("report_job"):
            await job_area(ctx, "report_job", "Create it", start, show, again="Create it again with the latest changes")
        ui.label("The report contains no images. It opens in your web browser, where you can print it or save it as a PDF.").classes("text-sm rb-muted")
        if key in ("tip", "device", "reported"):
            with ui.row().classes("items-center gap-1 text-sm rb-muted"):
                ui.label("For Griffeye, AXIOM, and other tools that use Project VIC's format:")
                ui.link("export a VICS file", "/export/vics")


BLOCKS: dict[str, Callable[[Guide], Awaitable[None]]] = {n[2:]: f for n, f in list(globals().items()) if n.startswith("b_") and callable(f)}

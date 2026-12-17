"""Transform + Investigate sections and the results page."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi.responses import RedirectResponse
from nicegui import background_tasks, ui

from frontend.workspace import client as api
from frontend.workspace.components import ResultGrid, ScopePicker, path_input, prep_dialog
from frontend.workspace.jobs_ui import StatusLine, submitted_notice
from frontend.workspace.shell import active_case_id, card, fmt_eta, frame

TOOL_ICONS = {
    "image_matching": "image_search", "search_images": "manage_search", "find_face": "face", "search_text": "text_snippet",
    "deepfakes": "gpp_maybe", "age_gender": "groups",
}
TX_ICONS = {"transcribe_audio": "record_voice_over", "describe_images": "description", "extract_text": "article", "summarize_docs": "summarize"}


def _cards(items: list[dict], base: str, icons: dict, suffix: str = "") -> None:
    with ui.element("div").classes("w-full grid gap-4").style("grid-template-columns: repeat(auto-fill, minmax(320px,1fr))"):
        for i, t in enumerate(items, 1):
            with ui.element("div").classes("rb-card p-5"):
                with ui.row().classes("items-center gap-3"):
                    ui.icon(icons.get(t["key"], "build")).classes("text-3xl text-[#881c1c]")
                    ui.label(f"{i}. {t['title']}").classes("text-xl font-bold")
                ui.label(t["summary"]).classes("rb-muted")
                if t.get("available") is False:
                    ui.label(t.get("reason") or "unavailable").classes("text-sm text-red-700")
                if t.get("model"):
                    ui.label(f"Model: {t['model']}").classes("text-xs rb-muted")
                ui.button("Run", on_click=lambda k=t["key"]: ui.navigate.to(f"{base}/{k}{suffix}")).classes("rb-primary mt-2")


# ---------------------------------------------------------------------------
# Transform
# ---------------------------------------------------------------------------
@ui.page("/transform")
async def transform_page(archive: int | None = None) -> None:
    col = await frame("transform", "Transform", "Turn data archives into derived data archives that can be searched, reviewed, tagged and exported.")
    with col:
        _cards(await api.get("/transforms"), "/transform", TX_ICONS, f"?archive={archive}" if archive else "")


@ui.page("/transform/{key}")
async def transform_tool(key: str, archive: int | None = None) -> None:
    """archive: run on that data archive (from its ⋮ menu)."""
    tx = next(t for t in await api.get("/transforms") if t["key"] == key)
    col = await frame("transform", tx["title"], tx["summary"])
    with col:
        prog = ui.column().classes("w-full")  # above the form, so the Submitted notice is seen
        with card():
            picker = ScopePicker("Run on", hint="Creates or extends one derived archive per source archive. Only files without an output are processed.")
            plan_box = ui.column().classes("w-full gap-1 mt-2")
            with ui.row().classes("items-center gap-3 mt-2"):
                run_btn = ui.button("Run", on_click=lambda: run()).classes("rb-primary")
                again_btn = ui.button("Run again as a new archive", icon="replay", on_click=lambda: run(again=True)).props("outline no-caps")
                again_btn.set_visibility(False)

    state: dict = {"plan": None}

    async def refresh_plan():
        s = picker.value()
        plan_box.clear()
        if not s:
            return
        p = await api.post(f"/transforms/{key}/plan", {"scope": s})
        state["plan"] = p
        with plan_box:
            if not p["groups"]:
                ui.label("Nothing in this scope that this transform applies to.").classes("text-amber-700")
            for g in p["groups"]:
                if g["missing"]:
                    what = "new archive" if g["new_archive"] else "adds to"
                    ui.label(f"{g['archive']['label']} → {g['derived_label']} ({what}): {g['missing']} file(s) to process (≈ {fmt_eta(g['eta_s'])})").classes("text-sm")
                else:
                    with ui.row().classes("items-center gap-1"):
                        ui.icon("check_circle").classes("text-green-600")
                        ui.label(f"{g['archive']['label']} → {g['derived_label']}: up to date").classes("text-sm")
            if p["groups"] and not p["needs_work"]:
                ui.label("Every file already has an output. To get a fresh set (models can give different answers, or may have "
                         "been updated), run again as a new archive — the existing one is kept.").classes("text-sm rb-muted")
            for u in p["unavailable"]:
                ui.label(u["reason"]).classes("text-sm text-red-700")
        usable = bool(p["groups"]) and not p["unavailable"]
        run_btn.set_enabled(bool(p["needs_work"]) and usable)
        again_btn.set_visibility(usable and not p["needs_work"])
        again_btn.enable()

    picker.on_change = refresh_plan

    async def submit(again: bool = False):
        r = await api.post("/jobs", {"type": "transform", "transform": key, "scope": picker.value(), "again": again})
        suffix = " (again, as a new archive)" if again else ""
        submitted_notice(prog, r["job_id"], f"{tx['title']} on {state['plan'].get('scope_label', 'the selection')}{suffix}",
                         on_done=lambda _j: refresh_plan())  # show the new state ("up to date") and re-enable the buttons
        run_btn.disable()  # this scope is now queued; changing the scope re-plans
        again_btn.disable()

    async def run(again: bool = False):
        p = state["plan"]
        if not p:
            return
        if again:
            p = await api.post(f"/transforms/{key}/plan", {"scope": picker.value(), "again": True})
        todo = [g for g in p["groups"] if g["missing"]]
        groups = [{"label": ("NEW: " if g["new_archive"] else "ADD TO: ") + g["derived_label"],
                   "steps": [{"label": tx["title"], "missing": g["missing"], "eta_s": g["eta_s"]}], "ready": []} for g in todo]
        n_new = sum(1 for g in todo if g["new_archive"])
        parts = [f"create {n_new} new derived archive(s)" if n_new else "", f"add to {len(todo) - n_new} existing one(s)" if len(todo) > n_new else ""]
        intro = (f"This will {' and '.join(x for x in parts if x)} for {p['scope_label']}. "
                 + ("Existing derived archives are kept as they are. " if again else "Only files without an output are processed. ")
                 + "It runs in the background.")
        prep_dialog({"groups": groups, "total_eta_s": p["total_eta_s"], "rough": p["rough"], "scope_label": p["scope_label"], "unavailable": p["unavailable"]},
                    tx["title"], lambda: submit(again), tool_eta_s=0,
                    heading=f"{tx['title']}" + (" — again, as a new archive" if again else ""), intro=intro, group_prefix="", then=False)

    await picker.load({"kind": "archive", "id": archive} if archive else None)


# ---------------------------------------------------------------------------
# Investigate
# ---------------------------------------------------------------------------
@ui.page("/investigate")
async def investigate_page(archive: int | None = None) -> None:
    col = await frame("investigate", "Investigate", "Targeted tools. Each runs on a case, a single data archive or a tag, and prepares what it needs.")
    with col:
        tools = await api.get("/tools")
        _cards(tools, "/investigate", TOOL_ICONS, f"?archive={archive}" if archive else "")


def _field(f: dict):
    t = f["type"]
    if t == "file":
        return path_input(f["label"], mode="file", exts=(".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"))
    if t == "text":
        return ui.input(f["label"]).props("outlined").classes("w-full")
    if t == "number":
        return ui.number(f["label"], value=f.get("default")).props("outlined").classes("w-72")
    if t == "select":
        return ui.select({o["key"]: o["label"] for o in f["options"]}, value=f.get("default"), label=f["label"]).props("outlined").classes("w-96")
    if t == "multi":
        ui.label(f["label"]).classes("font-semibold")
        boxes = {}
        with ui.column().classes("gap-0"):
            for o in f["options"]:
                boxes[o["key"]] = ui.checkbox(o["label"], value=o["key"] in (f.get("default") or []))

        class Multi:
            @property
            def value(self):
                return [k for k, b in boxes.items() if b.value]

            @value.setter
            def value(self, keys):
                for k, b in boxes.items():
                    b.value = k in (keys or [])

        return Multi()
    return ui.input(f["label"])


@ui.page("/investigate/{key}")
async def investigate_tool(key: str, archive: int | None = None, tag: int | None = None, job: int | None = None) -> None:
    """?job=N shows that run (its scope, settings, status and results). Every run puts its number in the address, so
    Back (e.g. from the job page), reload and bookmarks return to it."""
    tool = next(t for t in await api.get("/tools") if t["key"] == key)
    col = await frame("investigate", tool["title"], tool["summary"])
    with col:
        with card():
            picker = ScopePicker("Run on", hint="On a case, the tool covers every relevant data archive in it; on a tag, every file with that tag.")
            if tool.get("hint"):
                ui.label(tool["hint"]).classes("text-sm text-amber-800")
            ui.separator().classes("my-2")
            fields = {f["key"]: _field(f) for f in tool["fields"]}
            run_btn = ui.button("Run", icon="play_arrow", on_click=lambda: run()).classes("rb-primary mt-3")
        prog = ui.column().classes("w-full")
        results = ui.column().classes("w-full").style("scroll-margin-top: 72px")  # clear the sticky header

    def params() -> dict:
        out = {}
        for k, el in fields.items():
            v = el.value
            if v in ("", None):
                continue
            out[k] = v
        return out

    def follow(job_id: int, scroll: bool = True, note: str | None = None) -> None:
        """Inline status line for a run of this tool; the matches appear here when it completes."""
        # replace, not push: Back from here still goes to the previous page, and Back to here shows this run
        client = ui.context.client
        js = f"history.replaceState(history.state, '', '/investigate/{key}?job={job_id}')"

        async def set_address() -> None:  # while the page is still being built the browser isn't connected yet
            await client.connected()
            client.run_javascript(js)

        background_tasks.create(set_address(), name="investigate-address")
        prog.clear()
        results.clear()
        run_btn.disable()

        async def done(j: dict) -> None:
            run_btn.enable()
            if j["status"] != "succeeded":
                return
            await show(j["id"])
            if scroll:  # bring the results header (count, Select all, Tag) into view
                ui.run_javascript(f"setTimeout(() => getHtmlElement({results.id}).scrollIntoView("
                                  "{behavior: 'smooth', block: 'start'}), 100)")

        with prog:
            if note:
                ui.label(note).classes("text-sm rb-muted")
            StatusLine(job_id, done, reveal=scroll)

    async def submit(scope: dict, p: dict):
        r = await api.post("/jobs", {"type": "tool", "tool": key, "scope": scope, "params": p})
        follow(r["job_id"])

    async def show(job_id: int):
        res = await api.get(f"/jobs/{job_id}/results")
        results.clear()
        with results:
            settings = {s["key"]: s["value"] for s in await api.get("/settings")}
            ResultGrid(res["rows"], blur=bool(settings.get("blur_default", True)), case_id=active_case_id())

    async def run():
        scope = picker.value()
        if not scope:
            ui.notify("Choose what to run on", type="warning")
            return
        p = params()
        missing = [f["label"] for f in tool["fields"] if f.get("required") and not p.get(f["key"])]
        if missing:
            ui.notify(f"Required: {', '.join(missing)}", type="warning")
            return
        plan = await api.post(f"/tools/{key}/plan", {"scope": scope, "params": p})
        if plan["unavailable"]:
            ui.notify("; ".join(u["reason"] for u in plan["unavailable"]), type="negative")
            return
        if plan["needs_prep"]:
            prep_dialog(plan, tool["title"], lambda: submit(scope, p))
        else:
            await submit(scope, p)

    def restore_form(j: dict) -> None:
        for k, v in ((j.get("params") or {}).get("params") or {}).items():
            if k in fields:
                fields[k].value = v

    def when(j: dict) -> str:
        t = j.get("finished_at") or j.get("created_at")
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(str(t))).total_seconds()
        if age < 3600:
            return f"{max(1, round(age / 60))} min ago"
        return datetime.fromisoformat(str(t)).astimezone().strftime("%b %d, %H:%M")

    # A specific run (from the address), else a run of this tool that is still going or finished within the hour.
    j = None
    if job:
        try:
            j = await api.get(f"/jobs/{job}")
        except api.ApiError:
            j = None
        if not j or j["type"] != "tool" or j.get("tool_key") != key:
            ui.notify(f"Run #{job} is not a {tool['title']} run", type="warning")
            j = None
    else:
        last = await api.get("/jobs", type="tool", tool_key=key, limit=1)
        if last:
            c = last[0]
            recent = c.get("finished_at") and (datetime.now(timezone.utc) - datetime.fromisoformat(str(c["finished_at"]))).total_seconds() < 3600
            if c["status"] in ("queued", "running") or (c["status"] == "succeeded" and recent):
                j = c

    preset = {"kind": "archive", "id": archive} if archive else ({"kind": "tag", "id": tag} if tag else None)
    if j and j.get("scope"):
        preset = j["scope"]
    await picker.load(preset)
    if j:
        restore_form(j)
        if j["status"] in ("queued", "running"):
            follow(j["id"], scroll=False)
        else:
            follow(j["id"], scroll=False, note=f"Run #{j['id']} ({when(j)}): {j['title']}")


@ui.page("/results/{job_id}")
async def results_page(job_id: int):
    """Old address for a run's matches: runs now open on their tool page."""
    j = await api.get(f"/jobs/{job_id}")
    guide = (j.get("params") or {}).get("guide")
    if guide:
        return RedirectResponse(f"/guide/{guide['id']}?step={guide['step']}")
    if j.get("type") == "tool" and j.get("tool_key"):
        return RedirectResponse(f"/investigate/{j['tool_key']}?job={job_id}")
    col = await frame("investigate", j["title"], (j.get("result_summary") or {}).get("message"))
    res = await api.get(f"/jobs/{job_id}/results")
    settings = {s["key"]: s["value"] for s in await api.get("/settings")}
    with col:
        ResultGrid(res["rows"], blur=bool(settings.get("blur_default", True)), case_id=j.get("case_id"))

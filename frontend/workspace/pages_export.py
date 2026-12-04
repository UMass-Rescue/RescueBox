"""Export: choose an export, scope, folder and options; runs as a background job (Open folder on completion)."""

from __future__ import annotations

from nicegui import ui

from frontend.workspace import client as api
from frontend.workspace.components import ScopePicker, path_input
from frontend.workspace.jobs_ui import submitted_notice
from frontend.workspace.shell import card, frame

ICONS = {"vics": "shield", "semantic_hashes": "fingerprint", "reviewed_report": "summarize", "case_jsonld": "account_tree", "derived": "drive_file_move"}


@ui.page("/export")
async def export_page() -> None:
    col = await frame("export", "Export", "Hand results to other tools and agencies.")
    exps = await api.get("/exporters")
    with col:
        ui.label("CHOOSE AN EXPORT").classes("text-xs font-bold tracking-wide rb-muted")
        with ui.element("div").classes("w-full grid gap-4").style("grid-template-columns: repeat(auto-fill, minmax(320px,1fr))"):
            for i, e in enumerate(exps, 1):
                with ui.element("div").classes("rb-card p-5"):
                    with ui.row().classes("items-center gap-3"):
                        ui.icon(ICONS.get(e["key"], "ios_share")).classes("text-3xl text-[#881c1c]")
                        ui.label(f"{i}. {e['title']}").classes("text-xl font-bold")
                    ui.label(e["summary"]).classes("rb-muted")
                    ui.label("Scope: " + " / ".join({"case": "case", "archive": "data archive", "tag": "tag"}[s] for s in e["scopes"])).classes("text-xs rb-muted")
                    ui.button("Export", on_click=lambda k=e["key"]: ui.navigate.to(f"/export/{k}")).classes("rb-primary mt-2")


@ui.page("/export/{key}")
async def export_form(key: str) -> None:
    e = next(x for x in await api.get("/exporters") if x["key"] == key)
    settings = {s["key"]: s["value"] for s in await api.get("/settings")}
    col = await frame("export", e["title"], e["summary"])
    with col:
        prog = ui.column().classes("w-full")  # above the form, so the Submitted notice is seen
        with card():
            picker = ScopePicker("Scope", narrow="case" in e["scopes"], kinds=tuple(e["scopes"]))
            out = path_input("Output folder", mode="dir")
            out.set_value(settings.get("export_dir", ""))
            opts = {}
            if e["options"]:
                ui.label("Include").classes("font-semibold mt-2")
                for o in e["options"]:
                    cb = ui.checkbox(o["label"], value=o["default"])
                    if o.get("locked"):
                        cb.props("disable")
                    opts[o["key"]] = cb
            if key == "vics":
                ui.label("Verdict → VICS category mapping is set in Settings (an agency decision).").classes("text-xs rb-muted")
            ui.button("Export", icon="ios_share", on_click=lambda: run()).classes("rb-primary mt-2")

    async def run():
        scope = picker.value()
        if not scope:
            ui.notify("Choose a scope", type="warning")
            return
        r = await api.post("/jobs", {"type": "export", "exporter": key, "scope": scope, "out_dir": out.value,
                                     "options": {k: cb.value for k, cb in opts.items()}})
        submitted_notice(prog, r["job_id"], f"Export {e['title']}")

    await picker.load()

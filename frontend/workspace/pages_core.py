"""Home, Cases, Import, Jobs, Settings, About."""

from __future__ import annotations



from nicegui import app, ui

from frontend.workspace import client as api
from frontend.workspace.components import JobProgress, confirm_typed, path_input
from frontend.workspace.jobs_ui import job_actions, open_review, submitted_notice, watch
from frontend.workspace.shell import active_case_id, card, fmt_bytes, fmt_eta, frame, page_dialog, set_active_case

SECTIONS = [  # (name, href, icon, description, is a numbered workflow step)
    ("Cases", "/cases", "folder_shared", "Optional groupings of data archives.", True),
    ("Archives", "/archives", "inventory_2", "Every data archive, in a case or not: rename, add to a case, delete.", False),
    ("Import", "/import", "move_to_inbox", "Turn a folder or UFDR into a labeled data archive.", True),
    ("Transform", "/transform", "auto_fix_high", "Derive new archives: transcripts, descriptions, document text.", True),
    ("Investigate", "/investigate", "search", "Targeted tools on a case, a data archive or a tag.", True),
    ("Review", "/review", "fact_check", "Work through files with exposure controls and verdicts.", True),
    ("Export", "/export", "ios_share", "Hand results to other tools and agencies.", True),
]


@ui.page("/workspace")
async def home() -> None:
    col = await frame("", "Workspace", "Every tool, on any case, archive or tag, in any order.")
    cases = await api.get("/cases")
    archives = await api.get("/archives")
    jobs = await api.get("/jobs", limit=5)
    originals = [a for a in archives if a["kind"] != "derived"]
    loose = sum(1 for a in originals if not a.get("case_refs"))
    counts = {
        "Cases": f"{len(cases)} case(s)",
        "Archives": f"{len(originals)} data archive(s)" + (f" · {loose} not in any case" if loose else ""),
        "Import": "Folder or UFDR",
        "Transform": f"{len([a for a in archives if a['kind'] == 'derived'])} derived archive(s)",
        "Investigate": "6 tools",
        "Review": f"{sum(c['n_reviewed'] for c in cases)} verdict(s)",
        "Export": "5 formats",
    }
    with col:
        with ui.element("div").classes("w-full grid gap-4").style("grid-template-columns: repeat(auto-fill, minmax(300px,1fr))"):
            step = 0
            for name, href, icon, desc, is_step in SECTIONS:
                step += is_step
                with ui.element("div").classes("rb-card p-5 cursor-pointer hover:shadow-md").on("click", lambda h=href: ui.navigate.to(h)):
                    with ui.row().classes("items-center gap-3"):
                        ui.icon(icon).classes("text-3xl text-[#881c1c]")
                        ui.label(f"{step}. {name}" if is_step else name).classes("text-xl font-bold")
                    ui.label(desc).classes("rb-muted")
                    ui.label(counts[name]).classes("text-sm font-semibold mt-2")
        if jobs:
            ui.label("Recent jobs").classes("text-lg font-bold mt-4")
            for j in jobs:
                with ui.row().classes("items-center gap-2"):
                    ui.badge(j["status"])
                    ui.link(j["title"], "/jobs")


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------
def archive_card(a: dict, case: dict | None = None, on_change=None, nested: bool = False, show_cases: bool = False,
                 extra=None) -> None:
    """One data archive. case: the case page it is shown on (adds Detach); show_cases: list the cases it is in;
    extra: draws more inside the card, under its details (the Archives page's transformations toggle)."""
    kind = {"folder": "Folder", "ufdr": "UFDR", "derived": "Derived"}.get(a["kind"], a["kind"])
    original = a["kind"] != "derived"  # transformations follow their parent into and out of cases
    with ui.element("div").classes("rb-card p-4 " + ("ml-8 bg-slate-50" if nested else "w-full")).style(
            "width: calc(100% - 2rem)" if nested else ""):
        with ui.row().classes("w-full items-center"):
            ui.icon("subdirectory_arrow_right" if nested else ("smartphone" if a["kind"] == "ufdr" else "folder")).classes("text-2xl text-[#881c1c]")
            with ui.column().classes("gap-0 grow"):
                ui.label(a["label"]).classes("font-bold text-lg")
                bits = [kind, f"{a['n_files']:,} files", fmt_bytes(a["bytes"])]
                if a.get("device_name"):
                    bits.append(a["device_name"])
                if a.get("ingested_at"):
                    bits.append(f"ingested {str(a['ingested_at'])[:16].replace('T', ' ')}")
                if a["status"] != "ready":
                    bits.append("NOT FULLY ADDED" if a["status"] == "failed" else a["status"].upper())
                ui.label(" · ".join(bits)).classes("text-sm rb-muted")
                if a.get("source_path"):
                    ui.label(a["source_path"]).classes("text-xs font-mono rb-muted")
                kinds = ", ".join(f"{v} {k}" for k, v in sorted((a.get("by_kind") or {}).items(), key=lambda kv: -kv[1]))
                if kinds:
                    ui.label(kinds).classes("text-xs rb-muted")
                if show_cases and original:
                    with ui.row().classes("items-center gap-1 mt-1"):
                        if a.get("case_refs"):
                            ui.label("In").classes("text-xs rb-muted")
                            for c in a["case_refs"]:
                                ui.link(c["case_number"], f"/cases/{c['id']}").classes("rb-chip no-underline")
                        else:
                            ui.label("Not in any case").classes("text-xs font-semibold text-amber-800")
                if extra:
                    extra()
            with ui.button(icon="more_vert").props("flat round"):
                with ui.menu():
                    if a["status"] == "failed":
                        async def finish_adding():
                            try:
                                j = await api.post(f"/archives/{a['id']}/resume", {"case_id": case["id"] if case else None})
                            except api.ApiError as e:
                                ui.notify(e.detail, type="warning")
                                return
                            ui.navigate.to(f"/jobs/{j['job_id']}")

                        ui.menu_item("Finish adding", finish_adding)
                        ui.separator()
                    ui.menu_item("Investigate…", lambda: ui.navigate.to(f"/investigate?archive={a['id']}"))
                    ui.menu_item("Transform…", lambda: ui.navigate.to(f"/transform?archive={a['id']}"))
                    ui.menu_item("Review (browse)", lambda: review_archive(a))
                    ui.separator()
                    if original:
                        ui.menu_item("Add to another case…" if case else "Add to case…", lambda: add_to_case_dialog(a, on_change))
                    ui.menu_item("Rename…", lambda: rename_dialog(a, on_change))
                    if case and not nested:
                        async def detach():
                            await api.delete(f"/cases/{case['id']}/archives/{a['id']}")
                            ui.notify(f"Detached '{a['label']}' from {case['case_number']}")
                            if on_change:
                                await on_change()
                        ui.menu_item("Detach from case", detach)
                    ui.separator()
                    ui.menu_item("Delete permanently…", lambda: delete_archive_dialog(a, on_change))


async def review_archive(a: dict) -> None:
    """Review (browse): straight into a browse-and-tag review of the archive; its Configure button changes the settings."""
    try:
        r = await api.post(f"/archives/{a['id']}/review", {"mode": app.storage.user.get("review_mode", "image")})
    except api.ApiError as e:
        ui.notify(e.detail, type="warning")
        return
    open_review(r)


async def add_to_case_dialog(a: dict, on_change=None) -> None:
    cases = await api.get("/cases")
    have = {c["id"] for c in a.get("case_refs") or []}
    options = [c for c in cases if c["id"] not in have]
    with page_dialog() as dlg, ui.card().classes("w-[480px]"):
        ui.label(f"Add '{a['label']}' to a case").classes("text-lg font-bold")
        ui.label("Its transformations come along. Verdicts belong to each case, so its files are unreviewed in a case "
                 "that had none of them.").classes("text-sm rb-muted")
        checks = {c["id"]: ui.checkbox(c["case_number"]) for c in options}
        if not cases:
            ui.label("No cases yet.").classes("rb-muted")
        elif not options:
            ui.label("It is already in every case.").classes("rb-muted")

        async def go():
            chosen = [cid for cid, cb in checks.items() if cb.value]
            if not chosen:
                ui.notify("Tick a case", type="warning")
                return
            for cid in chosen:
                await api.put(f"/cases/{cid}/archives/{a['id']}")
            dlg.close()
            names = ", ".join(c["case_number"] for c in options if c["id"] in chosen)
            ui.notify(f"Added '{a['label']}' to {names}", type="positive")
            if on_change:
                await on_change()

        with ui.row().classes("w-full items-center"):
            ui.button("New case with it…", icon="add", on_click=lambda: ui.navigate.to(f"/cases?new=1&archive={a['id']}")).props("flat no-caps")
            ui.space()
            ui.button("Cancel", on_click=dlg.close).props("flat")
            if options:
                ui.button("Add", on_click=go).classes("rb-primary")
    dlg.open()


def rename_dialog(a: dict, on_change) -> None:
    with page_dialog() as dlg, ui.card().classes("w-[480px]"):
        ui.label("Rename data archive").classes("text-lg font-bold")
        inp = ui.input("Archive label", value=a["label"]).props("outlined").classes("w-full")

        async def save():
            try:
                await api.patch(f"/archives/{a['id']}", {"label": inp.value})
            except api.ApiError as e:
                ui.notify(e.detail, type="negative")
                return
            dlg.close()
            if on_change:
                await on_change()

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat")
            ui.button("Save", on_click=save).classes("rb-primary")
    dlg.open()


async def delete_archive_dialog(a: dict, on_change=None) -> None:
    p = await api.get(f"/archives/{a['id']}/deletion-preview")
    arch = p["archive"]
    if p["is_derived"]:
        lines = [
            f"This removes the **{p['n_files']:,}** outputs RescueBox generated for **{arch['label']}**, plus their tags, verdicts and search indexes.",
            "Everything in a transformation was generated by RescueBox. You can re-create it by running the same Transform again.",
        ]
        note = "The parent archive and the original evidence are not affected."
    else:
        lines = [
            f"**This cannot be undone.** RescueBox will remove for **{arch['label']}**:",
            f"- {p['n_unique']:,} file record(s) that only this archive"
            + (" and its derived archives hold" if p["derived"] else " holds")
            + ", with their hashes, embeddings and texts",
            "- thumbnails, working copies and extracted files",
        ]
        if p["derived"]:
            lines.append(f"- {len(p['derived'])} derived archive(s): " + ", ".join(d["label"] for d in p["derived"]))
        if p["n_verdicts"] or p["n_tags"]:
            lines.append(f"- {p['n_verdicts']} verdict(s) and {p['n_tags']} tag assignment(s) on that content")
        if p["n_shared"]:
            lines.append(f"{p['n_shared']:,} file(s) that other archives also hold are kept, with their hashes and verdicts.")
        note = f"Your source {'UFDR' if arch['kind'] == 'ufdr' else 'folder'} {arch['source_path']} is not touched."
    if p.get("cases"):
        n = len(p["cases"])
        lines.append(f"It is removed from {'case' if n == 1 else f'the {n} cases'} **{', '.join(p['cases'])}**.")

    async def go():
        r = await api.delete(f"/archives/{a['id']}", confirm_label=arch["label"])
        watch(r["job_id"])  # notification when the deletion finishes
        ui.notify(f"Deleting '{arch['label']}' in the background…")
        if on_change:
            ui.timer(2.0, on_change, once=True)

    confirm_typed(
        f"Permanently delete {'this transformation' if p['is_derived'] else 'RescueBox data for'} '{arch['label']}'?",
        lines, arch["label"], "Delete permanently", go, note=note,
    )


@ui.page("/cases")
async def cases_page(new: int = 0, archive: int | None = None) -> None:
    """new=1 opens the New case dialog; archive: tick that data archive in it (from an archive's Add to case)."""
    col = await frame("cases", "Cases", "Optional groupings of data archives.")
    with col:
        with ui.row().classes("w-full"):
            ui.space()
            ui.button("New case", icon="add", on_click=lambda: new_case_dialog()).classes("rb-primary")
        box = ui.column().classes("w-full gap-3")

    async def load():
        box.clear()
        cases = await api.get("/cases")
        with box:
            if not cases:
                ui.label("No cases yet. Cases are optional.").classes("rb-muted text-lg")
            for c in cases:
                active = c["id"] == active_case_id()
                with ui.element("div").classes("rb-card p-4 w-full cursor-pointer hover:shadow-md").on("click", lambda c=c: ui.navigate.to(f"/cases/{c['id']}")):
                    with ui.row().classes("items-center w-full"):
                        ui.icon("folder_shared").classes("text-3xl text-[#881c1c]")
                        with ui.column().classes("gap-0 grow"):
                            ui.label(c["case_number"]).classes("text-xl font-bold")
                            ui.label(f"{c['n_archives']} data archive(s) · {c['n_files']:,} files · {c['n_reviewed']} reviewed · investigators: {c['investigators'] or '—'}").classes("rb-muted text-sm")
                        if active:
                            ui.badge("open", color="primary")

    async def new_case_dialog():
        archives = [a for a in await api.get("/archives") if a["parent_archive_id"] is None]
        with page_dialog() as dlg, ui.card().classes("w-[560px]"):
            ui.label("New case").classes("text-xl font-bold")
            num = ui.input("Case Number/ID *").props("outlined").classes("w-full")
            inv = ui.input("Investigators").props("outlined").classes("w-full")
            checks = {}
            if archives:
                ui.label("Attach existing data archives").classes("font-semibold mt-2")
                for a in archives:
                    checks[a["id"]] = ui.checkbox(f"{a['label']} ({a['n_files']} files)", value=a["id"] == archive)

            async def create():
                try:
                    c = await api.post("/cases", {"case_number": num.value, "investigators": inv.value,
                                                  "archive_ids": [k for k, cb in checks.items() if cb.value]})
                except api.ApiError as e:
                    ui.notify(e.detail, type="negative")
                    return
                set_active_case(c["id"])
                dlg.close()
                ui.notify(f"Case {c['case_number']} created and opened", type="positive")
                ui.navigate.to(f"/cases/{c['id']}")

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Create", on_click=create).classes("rb-primary")
        dlg.open()

    await load()
    if new:
        await new_case_dialog()


@ui.page("/cases/{cid}")
async def case_page(cid: int) -> None:
    try:
        c = await api.get(f"/cases/{cid}")
    except api.ApiError:
        col = await frame("cases", "Case not found")
        return
    col = await frame("cases", f"Case {c['case_number']}", f"Investigators: {c['investigators'] or '—'} · {c['n_reviewed']} file(s) reviewed")
    with col:
        with ui.row().classes("w-full gap-2"):
            if c["id"] != active_case_id():
                ui.button("Open this case", on_click=lambda: (set_active_case(c["id"]), ui.navigate.reload())).classes("rb-primary")
            ui.button("Import into this case", icon="move_to_inbox", on_click=lambda: (set_active_case(c["id"]), ui.navigate.to("/import"))).props("outline")
            ui.button("Attach archive", icon="add_link", on_click=lambda: attach_dialog()).props("outline")
            ui.space()
            ui.button("Delete case…", icon="delete", on_click=lambda: delete_case_dialog()).props("flat color=red")
        box = ui.column().classes("w-full gap-2")

    async def load():
        cc = await api.get(f"/cases/{cid}")
        box.clear()
        with box:
            if not cc["archives"]:
                ui.label("No data archives in this case yet — import one or attach an existing archive.").classes("rb-muted")
            for a in cc["archives"]:
                archive_card(a, cc, load, nested=a["parent_archive_id"] is not None)

    async def attach_dialog():
        cc = await api.get(f"/cases/{cid}")
        have = {a["id"] for a in cc["archives"]}
        options = {a["id"]: a["label"] for a in await api.get("/archives") if a["parent_archive_id"] is None and a["id"] not in have}
        with page_dialog() as dlg, ui.card().classes("w-[480px]"):
            ui.label("Attach data archive").classes("text-lg font-bold")
            if not options:
                ui.label("Every data archive is already attached.").classes("rb-muted")
            sel = ui.select(options, label="Data archive").props("outlined").classes("w-full")

            async def go():
                if sel.value:
                    await api.put(f"/cases/{cid}/archives/{sel.value}")
                    dlg.close()
                    await load()

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Attach", on_click=go).classes("rb-primary")
        dlg.open()

    async def delete_case_dialog():
        p = await api.get(f"/cases/{cid}/deletion-preview")
        also = {"v": False}

        def extra():
            if p["exclusive_archives"]:
                ui.checkbox(
                    f"Also delete the {len(p['exclusive_archives'])} data archive(s) no other case uses: "
                    + ", ".join(a["label"] for a in p["exclusive_archives"]),
                    on_change=lambda e: also.__setitem__("v", e.value),
                )

        async def go():
            await api.delete(f"/cases/{cid}", delete_archives=str(also["v"]).lower())
            if active_case_id() == cid:
                set_active_case(None)
            ui.notify(f"Case {c['case_number']} deleted")
            ui.navigate.to("/cases")

        confirm_typed(
            f"Delete case {c['case_number']}?",
            [f"Removes the case, its archive links and its **{p['n_verdicts']} verdict(s)** and notes.",
             "Data archives are kept unless you tick the box below."],
            c["case_number"], "Delete case", go, extra=extra,
        )

    await load()


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------
def _archive_text(a: dict) -> str:
    """What the Archives page's search looks in."""
    return " ".join(str(a.get(k) or "") for k in ("label", "device_name", "source_path", "cases")).lower()


@ui.page("/archives")
async def archives_page(loose: int = 0) -> None:
    """Every data archive, in a case or not; its transformations folded under it. loose=1: not in any case."""
    col = await frame("archives", "Data archives",
                      "Every data archive, whether or not it is in a case. Transformations are listed under the archive they were made from.")
    state: dict = {
        "q": "", "loose": bool(loose), "archives": [],
        "open": set(app.storage.user.get("archives_open", [])),  # archives whose transformations the user unfolded
    }
    with col:
        with ui.row().classes("w-full items-center gap-4"):
            ui.input(placeholder="Search label, device, source folder or case", on_change=lambda e: search(e.value)).props(
                "outlined dense clearable debounce=250").classes("w-96")
            ui.switch("Not in any case", value=state["loose"], on_change=lambda e: (state.__setitem__("loose", e.value), draw()))
            ui.space()
            ui.button("Import", icon="move_to_inbox", on_click=lambda: ui.navigate.to("/import")).props("outline")
        summary = ui.label().classes("text-sm rb-muted")
        box = ui.column().classes("w-full gap-2")

    def tree() -> tuple[list[dict], dict[int, list[dict]]]:
        """The top-level archives, and for each its transformations (and theirs, e.g. a summary of document text), in order."""
        arcs = state["archives"]
        ids = {a["id"] for a in arcs}
        tops = [a for a in arcs if a["parent_archive_id"] is None or a["parent_archive_id"] not in ids]
        kids: dict[int, list[dict]] = {}
        for a in arcs:
            if a["parent_archive_id"] in ids:
                kids.setdefault(a["parent_archive_id"], []).append(a)

        def below(a: dict) -> list[dict]:
            return [d for k in kids.get(a["id"], []) for d in (k, *below(k))]

        return tops, {t["id"]: below(t) for t in tops}

    def search(v: str | None) -> None:
        state["q"] = (v or "").strip().lower()
        draw()

    def toggle(aid: int) -> None:
        state["open"] ^= {aid}
        app.storage.user["archives_open"] = sorted(state["open"])
        draw()

    async def load() -> None:
        state["archives"] = await api.get("/archives")
        draw()

    def draw() -> None:
        tops, subs = tree()
        n_loose = sum(1 for a in tops if a["kind"] != "derived" and not a.get("case_refs"))
        summary.text = (f"{len(tops)} data archive(s) · {len(state['archives']) - len(tops)} transformation(s) · "
                        f"{n_loose} not in any case")
        q = state["q"]
        shown = [t for t in tops
                 if not (state["loose"] and t.get("case_refs"))
                 and (not q or any(q in _archive_text(a) for a in [t, *subs[t["id"]]]))]
        box.clear()
        with box:
            if not tops:
                ui.label("No data archives yet. Import a folder or UFDR to create one.").classes("rb-muted text-lg")
            elif not shown:
                ui.label("Every data archive is in a case." if state["loose"] and not q else "No data archives match.").classes("rb-muted")
            for t in shown:
                below = subs[t["id"]]
                n = len(below)
                if t["id"] in state["open"]:
                    listed, label = below, f"{n} transformation{'' if n == 1 else 's'}"
                elif q and q not in _archive_text(t):  # found through its transformations: show just those
                    listed = [d for d in below if q in _archive_text(d)]
                    label = f"{len(listed)} of {n} transformation{'' if n == 1 else 's'}"
                else:  # folded (a search that matches the archive itself keeps it folded)
                    listed, label = [], f"{n} transformation{'' if n == 1 else 's'}"

                def fold_toggle(t=t, label=label, unfolded=t["id"] in state["open"]) -> None:
                    ui.button(label, icon="expand_more" if unfolded else "chevron_right", on_click=lambda: toggle(t["id"])).props(
                        "flat dense no-caps color=primary").classes("mt-1 -ml-1").style("font-size: 13px").mark(f"transformations-{t['id']}")

                archive_card(t, None, load, show_cases=True, extra=fold_toggle if below else None)
                for d in listed:
                    archive_card(d, None, load, nested=True)

    await load()


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
IMPORT_OPTS = [
    ("md5", "MD5 hash", "Exact matches"),
    ("pdq", "PDQ hash", "Deduplication"),
    ("semantic", "Semantic hash", "Visually similar"),
    ("private", "Private semantic hash", "For sharing (anonymized; slow)"),
    ("essay", "Essay hash", "For safe matching (slow; Ollama)"),
]
EST = {"md5": 0.0, "pdq": 0.15, "semantic": 1.6, "private": 7.0, "essay": 7.0}


@ui.page("/import")
async def import_page() -> None:
    col = await frame("import", "Import", "Ingest raw evidence into a labeled data archive.")
    settings = {s["key"]: s["value"] for s in await api.get("/settings")}
    defaults = settings.get("import_defaults", {})
    cases = await api.get("/cases")
    state = {"kind": "folder", "preview": None}
    with col:
        progress_box = ui.column().classes("w-full")  # above the form, so the Submitted notice is seen
        with card():
            ui.label("Data to ingest").classes("font-semibold")
            ui.toggle({"folder": "Folder", "ufdr": "UFDR file"}, value="folder", on_change=lambda e: (state.__setitem__("kind", e.value), path.set_value(""), preview_box.clear())).props("no-caps")
            path = path_input(
                "Directory path or UFDR file",
                mode=lambda: "dir" if state["kind"] == "folder" else "file",
                on_change=lambda: ui.timer(0.01, do_preview, once=True),
            )
            preview_box = ui.row().classes("text-sm rb-muted")

            ui.label("Parameters").classes("font-semibold mt-3")
            with ui.row().classes("w-full gap-3 no-wrap"):
                label = ui.input("Archive label").props('outlined hint="Defaults to the folder or UFDR name"').classes("grow")
                desc = ui.input("Description (optional)").props("outlined bottom-slots").classes("grow")
            ui.label("Pre-processing").classes("font-semibold mt-3")
            with ui.element("div").classes("w-full grid gap-2").style("grid-template-columns: 1fr 1fr"):
                with ui.element("div").classes("rb-card p-3"):
                    ui.checkbox("SHA-256 + SHA-1", value=True).props("disable")
                    ui.label("Always computed").classes("text-xs rb-muted ml-10 -mt-2")
                boxes = {}
                eta_labels = {}
                for key, title, sub in IMPORT_OPTS:
                    with ui.element("div").classes("rb-card p-3"):
                        boxes[key] = ui.checkbox(title, value=defaults.get(key, key in ("md5", "pdq", "semantic")), on_change=lambda _: refresh_eta())
                        with ui.row().classes("ml-10 -mt-2 gap-2"):
                            ui.label(sub).classes("text-xs rb-muted")
                            eta_labels[key] = ui.label().classes("text-xs text-[#881c1c]")
            case_opts = {0: "— none —", **{c["id"]: c["case_number"] for c in cases}}
            add_case = ui.select(case_opts, value=active_case_id() or 0, label="Add to case (optional)").props("outlined").classes("w-96 mt-3")
            with ui.row().classes("mt-3 gap-2"):
                ui.button("Cancel", on_click=lambda: ui.navigate.to("/workspace")).props("outline")
                ui.button("Submit job", on_click=lambda: submit()).classes("rb-primary")

    def refresh_eta():
        p = state["preview"]
        n_img = (p or {}).get("by_kind", {}).get("image", 0)
        for k, lbl in eta_labels.items():
            lbl.text = f"≈ {fmt_eta(EST[k] * n_img)}" if p and boxes[k].value and EST[k] and n_img else ""

    async def do_preview():
        if not path.value:
            state["preview"] = None
            preview_box.clear()
            return
        try:
            p = await api.get("/imports/preview", kind=state["kind"], path=path.value)
        except api.ApiError as e:
            preview_box.clear()
            with preview_box:
                ui.label(e.detail).classes("text-red-700")
            return
        state["preview"] = p
        preview_box.clear()
        with preview_box:
            ui.icon("check_circle").classes("text-green-600")
            kinds = ", ".join(f"{v} {k}" for k, v in p["by_kind"].items())
            ui.label(f"{p['n_files']} files found ({kinds})" + (f" · device: {p['device_name']}" if p.get("device_name") else ""))
        if not label.value:
            label.set_value(p["default_label"])
        refresh_eta()

    async def submit():
        if not path.value:
            ui.notify("Choose a folder or UFDR file", type="warning")
            return
        body = {
            "kind": state["kind"], "path": path.value, "label": label.value, "description": desc.value,
            "options": {k: b.value for k, b in boxes.items()}, "case_id": add_case.value or None,
        }
        try:
            r = await api.post("/imports", body)
        except api.ApiError as e:
            ui.notify(e.detail, type="negative")
            return
        submitted_notice(progress_box, r["job_id"], f"Import '{body['label'] or (state['preview'] or {}).get('default_label', '')}'")
        # the form stays ready for the next import
        path.set_value("")
        label.set_value("")
        desc.set_value("")
        state["preview"] = None
        preview_box.clear()
        refresh_eta()


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
@ui.page("/jobs")
async def jobs_page() -> None:
    col = await frame("jobs", "Jobs", "Everything RescueBox runs in the background: imports, preparation, tools, transforms, exports, deletions.")
    jobs = await api.get("/jobs", limit=40)
    with col:
        if not jobs:
            ui.label("No jobs yet.").classes("rb-muted")
        for j in jobs:
            with card():
                JobProgress(j["id"], compact=True)
                s = j.get("result_summary") or {}
                with ui.row().classes("gap-2 items-center"):
                    ui.label(f"#{j['id']} · {str(j['created_at'])[:19].replace('T', ' ')}").classes("text-xs rb-muted")
                    if s.get("message"):
                        ui.label(s["message"]).classes("text-sm")
                    ui.button("Details", on_click=lambda j=j: ui.navigate.to(f"/jobs/{j['id']}")).props("flat dense no-caps")
                    for lbl, icon, fn in job_actions(j):
                        ui.button(lbl, icon=icon, on_click=fn).props("flat dense no-caps color=primary")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@ui.page("/settings")
async def settings_page() -> None:
    col = await frame("", "Settings", "Similarity thresholds, reviewer name, models and storage. Tool forms start from these values.")
    rows = await api.get("/settings")
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["group"], []).append(r)
    with col:
        for g, items in groups.items():
            with card():
                ui.label(g).classes("text-lg font-bold")
                for r in items:
                    with ui.row().classes("w-full items-center gap-3 no-wrap"):
                        v = r["value"]
                        if isinstance(v, bool):
                            el = ui.switch(r["label"], value=v)
                        elif isinstance(v, (int, float)):
                            el = ui.number(r["label"], value=v, step=0.01 if isinstance(v, float) else 1).props("outlined dense").classes("w-96")
                        elif isinstance(v, dict):
                            el = ui.input(r["label"], value=__import__("json").dumps(v)).props("outlined dense").classes("w-[36rem]")
                        else:
                            el = ui.input(r["label"], value=v).props("outlined dense").classes("w-[36rem]")
                        ui.label(r["help"]).classes("text-xs rb-muted grow")
                        if not r["is_default"]:
                            ui.badge("changed", color="amber")

                        async def save(el=el, r=r):
                            val = el.value
                            if isinstance(r["default"], dict):
                                val = __import__("json").loads(val)
                            elif isinstance(r["default"], int) and not isinstance(r["default"], bool):
                                val = int(val)
                            await api.put(f"/settings/{r['key']}", {"value": val})
                            ui.notify(f"Saved: {r['label']}")

                        async def reset(r=r):
                            await api.delete(f"/settings/{r['key']}")
                            ui.navigate.reload()

                        ui.button(icon="save", on_click=save).props("flat round dense").tooltip("Save")
                        ui.button(icon="restart_alt", on_click=reset).props("flat round dense").tooltip(f"Reset to default ({r['default']})")


@ui.page("/about")
async def about_page() -> None:
    col = await frame("", "About this spike")
    with col:
        ui.markdown(
            """
This is a **throwaway spike** of the *Investigation Workflow Rework* milestone (issues #141–#147),
built on the `spike/investigation-workflow` branch. It runs beside classic RescueBox:

- UI on **http://localhost:8090**, API on **http://localhost:8010/api/workspace**
- Data in the Postgres database **rescuebox_spike** and files under **~/.rescuebox/spike**
- Evidence folders and UFDRs are only ever read.

Deliberate shortcuts: one schema file instead of migrations, one job worker, no restart recovery
beyond marking jobs *interrupted*, estimates learned per feature but not per device, in-memory
near-duplicate search, no packaging.
"""
        )

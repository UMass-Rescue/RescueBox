"""Review: configure (scope, display, filters with live funnel) and the review workspace."""

from __future__ import annotations

from nicegui import app, ui

from frontend.workspace import client as api
from frontend.workspace.components import ScopePicker, file_facts, tag_dialog
from frontend.workspace.jobs_ui import StatusLine
from frontend.workspace.shell import card, fmt_eta, frame, raw

CAT = {1: ("Relevant", "v1"), 2: ("Second look", "v2"), 3: ("Not relevant", "v3")}


@ui.page("/review")
async def review_config(archive: int | None = None, tag: int | None = None) -> None:
    col = await frame("review", "Review", "Configure what to review, then work through the files.")
    settings = {s["key"]: s["value"] for s in await api.get("/settings")}
    filters = await api.get("/review/filters")
    tool_jobs = [j for j in await api.get("/jobs", limit=30) if j["type"] == "tool" and j["status"] == "succeeded"]
    state = {
        "order": [f["key"] for f in filters],
        "on": {"unreviewed": True},
        "params": {},
    }
    with col:
        with card():
            ui.label("1. What to review").classes("text-lg font-bold")
            picker = ScopePicker("", narrow=True, hint="Verdicts (1 Relevant · 2 Second look · 3 Not relevant) belong to a case. Reviewing a data archive or a tag is browse-and-tag only.")
        with card():
            ui.label("2. Display").classes("text-lg font-bold")
            blur = ui.switch("Blur + greyscale thumbnails", value=bool(settings.get("blur_default", True)))
            stack = ui.switch("Stack duplicates instead of hiding them", value=True, on_change=lambda _: refresh())
        with card():
            ui.label("3. Filters (applied in order)").classes("text-lg font-bold")
            flist = ui.column().classes("w-full gap-1")
            funnel = ui.label().classes("text-lg font-semibold mt-2")
        with ui.row().classes("w-full"):
            start_btn = ui.button("Prepare and start review", icon="play_arrow", on_click=lambda: start()).classes("rb-primary")
        prog = ui.column().classes("w-full")

    fmeta = {f["key"]: f for f in filters}

    def chosen() -> list[dict]:
        out = []
        scope = picker.value() or {}
        for k in state["order"]:
            if not state["on"].get(k):
                continue
            if fmeta[k]["case_only"] and scope.get("kind") != "case":
                continue
            item = {"key": k}
            if k in state["params"]:
                item["params"] = state["params"][k]
            out.append(item)
        return out

    async def refresh():
        scope = picker.value()
        if not scope:
            return
        f = await api.post("/review/plan", {"scope": scope, "filters": chosen()})
        steps = {s["key"]: s for s in f["steps"]}
        flist.clear()
        with flist:
            for i, k in enumerate(state["order"]):
                m = fmeta[k]
                disabled = m["case_only"] and scope["kind"] != "case"
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    cb = ui.checkbox(value=bool(state["on"].get(k)) and not disabled, on_change=lambda e, k=k: (state["on"].__setitem__(k, e.value), ui.timer(0.01, refresh, once=True)))
                    if disabled:
                        cb.props("disable")
                    ui.label(m["label"]).classes("w-80 " + ("rb-muted" if disabled else ""))
                    raw(f'<span class="rb-chip">{m["kind"]}</span>')
                    s = steps.get(k)
                    if disabled:
                        ui.label("case reviews only").classes("text-xs rb-muted")
                    elif s and s["ready"]:
                        ui.label(f"ready · {s['count_after']:,} after").classes("text-xs text-green-700")
                    elif s:
                        needs = "; ".join(f"{p['label'].lower()} {p['archive']} ({p['missing']})" for p in s["prep"])
                        ui.label(f"needs {needs} ≈ {fmt_eta(s['prep_eta_s'])}").classes("text-xs text-amber-700")
                    elif m["requires"]:
                        ui.label("needs " + ", ".join(m["requires"]).lower()).classes("text-xs rb-muted")
                    if k == "found_by":
                        opts = {j["id"]: f"#{j['id']} {j['title']}" for j in tool_jobs}
                        ui.select(opts, value=(state["params"].get(k) or {}).get("job_id"), label="Investigate run",
                                  on_change=lambda e: (state["params"].__setitem__("found_by", {"job_id": e.value}), ui.timer(0.01, refresh, once=True))).props("dense outlined").classes("w-80")
                    ui.space()
                    ui.button(icon="arrow_upward", on_click=lambda i=i: move(i, -1)).props("flat dense round size=sm")
                    ui.button(icon="arrow_downward", on_click=lambda i=i: move(i, 1)).props("flat dense round size=sm")
        nums = [f["start"]] + [s["count_after"] for s in f["steps"]]
        txt = " → ".join(f"{n:,}" if n is not None else "?" for n in nums)
        funnel.text = f"{txt} files to review" + ("" if all(s["ready"] for s in f["steps"]) else " (some filters need preparation first)")
        start_btn.text = "Start review" if all(s["ready"] for s in f["steps"]) else "Prepare and start review"

    def move(i: int, d: int):
        o = state["order"]
        j = i + d
        if 0 <= j < len(o):
            o[i], o[j] = o[j], o[i]
            ui.timer(0.01, refresh, once=True)

    async def start():
        scope = picker.value()
        if not scope:
            ui.notify("Choose what to review", type="warning")
            return
        r = await api.post("/review/sessions", {"scope": scope, "filters": chosen(), "stack": stack.value})
        q = f"?blur={int(blur.value)}"
        if "session_id" in r:
            ui.navigate.to(f"/review/session/{r['session_id']}{q}")
            return
        prog.clear()
        with prog:
            ui.label("Preparing filters — the review opens when they are ready.").classes("text-sm rb-muted")

            async def done(j):
                if j["status"] == "succeeded":
                    ui.navigate.to(f"/review/session/{j['result_summary']['session_id']}{q}")
                else:
                    start_btn.enable()
            start_btn.disable()
            StatusLine(r["job_id"], done)

    picker.on_change = refresh
    preset = {"kind": "archive", "id": archive} if archive else ({"kind": "tag", "id": tag} if tag else None)
    await picker.load(preset)


@ui.page("/review/session/{sid}")
async def review_session(sid: int, blur: int = 1) -> None:
    data = await api.get(f"/review/sessions/{sid}")
    sess = data["session"]
    browse_only = sess["browse_only"]
    col = await frame("review", None)
    state = {"status": "all" if browse_only else "unreviewed", "cur": 0, "blur": bool(blur), "revealed": set(), "archives": None,
             "size": int(app.storage.user.get("review_page_size", 48))}
    if not browse_only and data["counts"]["unreviewed"] == 0:
        state["status"] = "all"

    with col:
        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"Reviewing {sess['label']}").classes("text-2xl font-bold")
            for f in sess["filters"]:
                raw(f'<span class="rb-chip">{f["key"].replace("_", " ")}</span>')
            if sess["stack"]:
                raw('<span class="rb-chip">stacked</span>')
            if browse_only:
                ui.badge("browse + tag only", color="grey")
            ui.space()
            ui.button("Configure", icon="tune", on_click=lambda: ui.navigate.to("/review")).props("outline")
            blur_btn = ui.button("Blur on", on_click=lambda: toggle_blur()).props("outline")
        bar_row = ui.row().classes("w-full items-center gap-3")
        with ui.row().classes("w-full no-wrap gap-4 items-start"):
            side = ui.column().classes("w-56 shrink-0 rb-card p-3 gap-1")
            with ui.column().classes("grow gap-2 min-w-0").style("scroll-margin-top: 72px") as center:
                pager = ui.row().classes("w-full items-center gap-2")
                grid = ui.element("div").classes("w-full grid gap-2").style("grid-template-columns: repeat(auto-fill, minmax(150px,1fr));")
                pager_bottom = ui.row().classes("w-full items-center justify-center gap-2")
            detail = ui.column().classes("w-[420px] shrink-0 rb-card p-4 gap-2")
        ui.label("Keys: 1/2/3 verdict + next · ←/→ or J/K move · ↑/↓ move a row · PgUp/PgDn page · Space or R reveal/blur · T tag · N note · scroll with the mouse").classes("text-xs rb-muted")
    # Space and the arrows drive the review grid, so stop the browser from also scrolling the page with them
    # (except while typing in a field). The mouse wheel / trackpad still scrolls.
    ui.add_body_html("""<script>
    window.addEventListener('keydown', (e) => {
      const t = e.target, tag = (t && t.tagName) || '';
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || (t && t.isContentEditable)) return;
      if ([' ', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown'].includes(e.key)) e.preventDefault();
    }, {capture: true});
    </script>""")

    async def reload():
        nonlocal data
        # None = no archive filter; an empty list = every archive unticked (show nothing).
        arch = None if state["archives"] is None else ",".join(str(a) for a in state["archives"])
        data = await api.get(f"/review/sessions/{sid}", status=state["status"], archives=arch)
        state["cur"] = min(state["cur"], max(0, len(data["items"]) - 1))
        render()

    def toggle_blur():
        state["blur"] = not state["blur"]
        blur_btn.text = "Blur on" if state["blur"] else "Blur off"
        render()

    def render():
        items = data["items"]
        c = data["counts"]
        bar_row.clear()
        with bar_row:
            if not browse_only:
                total = c["all"] or 1
                ui.label(f"{c['reviewed']} of {c['all']} reviewed").classes("font-semibold")
                ui.linear_progress(value=c["reviewed"] / total, show_value=False).props("rounded size=10px color=primary").classes("w-96")
            else:
                ui.label(f"{c['all']} item(s)").classes("font-semibold")
        side.clear()
        with side:
            if not browse_only:
                ui.label("SHOW").classes("text-xs font-bold rb-muted")
                for key, label in (("unreviewed", "Unreviewed"), ("reviewed", "Reviewed"), ("all", "All")):
                    b = ui.button(f"{label} ({c[key]})", on_click=lambda k=key: set_status(k)).props("flat no-caps align=left dense").classes("w-full")
                    if state["status"] == key:
                        b.classes("bg-slate-100 font-bold")
            ui.label("ARCHIVES").classes("text-xs font-bold rb-muted mt-2")
            for a in data["archives"]:
                on = state["archives"] is None or a["id"] in state["archives"]
                ui.checkbox(a["label"], value=on, on_change=lambda e, aid=a["id"]: toggle_archive(aid, e.value)).classes("text-sm")
        size = state["size"]
        n_pages = max(1, -(-len(items) // size))
        page = min(state["cur"] // size, n_pages - 1)
        start = page * size
        for row, full in ((pager, True), (pager_bottom, False)):
            row.clear()
            if len(items) <= size and not full:
                continue
            with row:
                if full:
                    ui.label(f"{start + 1 if items else 0}–{min(start + size, len(items))} of {len(items)}").classes("text-sm rb-muted")
                    ui.space()
                ui.button(icon="chevron_left", on_click=lambda: goto_page(-1)).props("flat dense round").set_enabled(page > 0)
                ui.label(f"Page {page + 1} of {n_pages}").classes("text-sm")
                ui.button(icon="chevron_right", on_click=lambda: goto_page(1)).props("flat dense round").set_enabled(page < n_pages - 1)
                if full:
                    ui.select({24: "24 per page", 48: "48 per page", 96: "96 per page"}, value=size,
                              on_change=lambda e: set_page_size(e.value)).props("dense outlined options-dense").classes("w-36")
        grid.clear()
        with grid:
            if not items:
                if state["archives"] == []:
                    ui.label("No data archives selected. Tick one under Archives to see its files.").classes("rb-muted")
                else:
                    ui.label("Nothing to show. Switch to All to see decided files.").classes("rb-muted")
            for i, it in enumerate(items[start:start + size], start=start):
                cls = "rb-tile" + (" cur" if i == state["cur"] else "")
                with ui.element("div").classes(cls).on("click", lambda i=i: select(i)):
                    blur_cls = "rb-blur" if state["blur"] and it["sha"] not in state["revealed"] else ""
                    raw(f'<img src="{api.thumb(it["sha"])}" class="{blur_cls}" loading="lazy">')
                    if len(it["members"]) > 1:
                        raw(f'<span class="rb-badge">×{len(it["members"])}</span>')
                    if it["verdict"]:
                        name, vc = CAT[it["verdict"]]
                        raw(f'<span class="rb-vchip {vc}">{it["verdict"]} {name}{" ↻" if it["propagated"] else ""}</span>')
        ui.timer(0.01, render_detail, once=True)

    async def render_detail():
        detail.clear()
        items = data["items"]
        if not items:
            return
        it = items[state["cur"]]
        f = await api.get(f"/files/{it['sha']}", case_id=sess["case_id"])
        with detail:
            revealed = not state["blur"] or it["sha"] in state["revealed"]
            if f["media_kind"] == "image":
                raw(f'<img src="{api.full(it["sha"])}" class="{"" if revealed else "rb-blur"}" style="width:100%;border-radius:8px">').on(
                    "click", lambda: reveal())
                if not revealed:
                    ui.label("Click or press Space to reveal").classes("text-xs rb-muted")
            elif f["media_kind"] == "text":
                txt = await api.get(f"/files/{it['sha']}/text")
                ui.label(txt[:1500]).classes("text-xs whitespace-pre-wrap bg-slate-50 p-2 rounded max-h-64 overflow-auto")
            elif f["media_kind"] == "audio":
                ui.audio(api.full(it["sha"])).classes("w-full")
            ui.label(it["name"]).classes("font-semibold break-all")
            if len(it["members"]) > 1:
                ui.label(f"Stack of {len(it['members'])} near-duplicates; a verdict here applies to the stack (individually overridable).").classes("text-xs text-amber-800")
            if len(f["copies"]) > 1:
                ui.label(f"{len(f['copies'])} identical copies in {len({c['label'] for c in f['copies']})} archive(s)").classes("text-xs rb-muted")
            file_facts(f)
            with ui.row().classes("items-center gap-1"):
                ui.button("+ Tag", on_click=lambda: tag_dialog(it["members"], reload)).props("flat dense color=primary")
            if not browse_only:
                ui.label("VERDICT").classes("text-xs font-bold rb-muted")
                v = (f.get("verdict") or {})
                with ui.row().classes("gap-1"):
                    for k, (name, vc) in CAT.items():
                        b = ui.button(f"{k} {name}", on_click=lambda k=k: verdict(k)).props("no-caps dense" + ("" if v.get("category") == k else " outline"))
                        if v.get("category") == k:
                            b.classes("rb-primary")
                    if v:
                        ui.button(icon="backspace", on_click=lambda: clear_verdict()).props("flat dense round").tooltip("Clear verdict")
                if v.get("propagated_from"):
                    ui.label(f"Propagated from the stack representative {v['propagated_from'][:12]}… — set a verdict here to override.").classes("text-xs text-amber-800")
                note = ui.textarea("Add a note…", value=v.get("note") or "").props("outlined autogrow").classes("w-full")
                state["note_el"] = note
                ui.button("Save note", on_click=lambda: save_note(note.value)).props("flat dense color=primary")
                if v.get("reviewer") or v.get("decided_at"):
                    ui.label(f"{v.get('reviewer') or 'unknown reviewer'} · {str(v.get('decided_at'))[:16].replace('T', ' ')}").classes("text-xs rb-muted")

    def goto_page(delta: int) -> None:
        items = data["items"]
        size = state["size"]
        n_pages = max(1, -(-len(items) // size))
        page = min(max(state["cur"] // size + delta, 0), n_pages - 1)
        if page * size != state["cur"] - state["cur"] % size or delta == 0:
            state["cur"] = page * size
            render()
            ui.run_javascript(f"setTimeout(() => getHtmlElement({center.id}).scrollIntoView({{block: 'start'}}), 50)")

    def set_page_size(size: int) -> None:
        state["size"] = int(size)
        app.storage.user["review_page_size"] = int(size)
        render()

    def select(i: int):
        state["cur"] = i
        render()

    def reveal():
        items = data["items"]
        if items:
            state["revealed"].symmetric_difference_update({items[state["cur"]]["sha"]})
            render()

    async def set_status(k: str):
        state["status"] = k
        state["cur"] = 0
        await reload()

    async def toggle_archive(aid: int, on: bool):
        ids = {a["id"] for a in data["archives"]} if state["archives"] is None else set(state["archives"])
        (ids.add if on else ids.discard)(aid)
        state["archives"] = sorted(ids)
        await reload()

    async def verdict(k: int):
        items = data["items"]
        if not items or browse_only:
            return
        it = items[state["cur"]]
        await api.put("/verdicts", {"case_id": sess["case_id"], "sha256": it["sha"], "category": k, "members": it["members"]})
        ui.notify(f"{k} {CAT[k][0]}", position="bottom", timeout=800)
        if state["status"] == "unreviewed":
            await reload()  # decided item leaves the list; cursor stays → next item
        else:
            state["cur"] = min(state["cur"] + 1, len(items) - 1)
            await reload()

    async def clear_verdict():
        it = data["items"][state["cur"]]
        await api.delete("/verdicts", case_id=sess["case_id"], sha256=it["sha"])
        await reload()

    async def save_note(text: str):
        it = data["items"][state["cur"]]
        await api.put("/verdicts", {"case_id": sess["case_id"], "sha256": it["sha"], "category": None, "note": text})
        ui.notify("Note saved", position="bottom", timeout=800)
        await reload()

    async def on_key(e):
        if not e.action.keydown:
            return
        k = e.key.name if hasattr(e.key, "name") else str(e.key)
        items = data["items"]
        if k in ("1", "2", "3"):
            await verdict(int(k))
        elif k in ("ArrowRight", "j", "J", "ArrowLeft", "k", "K", "ArrowDown", "ArrowUp"):
            step = 1
            if k in ("ArrowDown", "ArrowUp"):  # one grid row
                step = int(await ui.run_javascript(
                    f"getComputedStyle(getHtmlElement({grid.id})).gridTemplateColumns.split(' ').length") or 1)
            if k in ("ArrowLeft", "k", "K", "ArrowUp"):
                step = -step
            new = state["cur"] + step
            if 0 <= new < len(items):
                state["cur"] = new
                render()
                ui.run_javascript("setTimeout(() => { const el = document.querySelector('.rb-tile.cur');"
                                  " if (el) { el.style.scrollMarginTop = '72px'; el.scrollIntoView({block: 'nearest'}); } }, 50)")
        elif k in ("PageDown", "PageUp"):
            goto_page(1 if k == "PageDown" else -1)
        elif k in (" ", "Space", "r", "R"):
            reveal()
        elif k in ("t", "T") and items:
            await tag_dialog(items[state["cur"]]["members"], reload)
        elif k in ("n", "N") and state.get("note_el") is not None:
            state["note_el"].run_method("focus")

    ui.keyboard(on_key=on_key, ignore=["input", "select", "textarea"])
    blur_btn.text = "Blur on" if state["blur"] else "Blur off"
    await reload()

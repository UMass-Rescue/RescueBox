"""Review: configure (scope, mode, display, filters with live funnel) and the review workspace.

Every item is a piece of original evidence. Image mode shows a grid of thumbnails (other kinds as icons); text
mode shows a list read through each item's texts: its own text, or the transcripts, image descriptions, extracted
document text and summaries generated from it. A verdict always counts toward the evidence and records what it
was decided from.
"""

from __future__ import annotations

import html
import re

from nicegui import app, ui

from frontend.workspace import client as api
from frontend.workspace.components import ScopePicker, file_facts, tag_dialog
from frontend.workspace.jobs_ui import StatusLine, open_file
from frontend.workspace.shell import card, fmt_eta, frame, raw

CAT = {1: ("Relevant", "v1"), 2: ("Second look", "v2"), 3: ("Not relevant", "v3")}
KIND_ICON = {"image": "image", "text": "article", "document": "description", "audio": "graphic_eq", "video": "movie", "other": "insert_drive_file"}
KIND_LABEL = {"image": "Image", "text": "Text", "document": "Document", "audio": "Audio", "video": "Video", "other": "File"}
OWN_TEXT, NO_TEXT = "Text", "No text yet"
TEXT_TRANSFORM = {  # which Transform gives evidence of each kind a text
    "audio": ("transcribe_audio", "Transcribe Audio"),
    "video": ("transcribe_audio", "Transcribe Audio"),
    "image": ("describe_images", "Describe Images"),
    "document": ("extract_text", "Extract Document Text"),
}
PII_NAMES = {"PERSON": "name", "PHONE_NUMBER": "phone number", "EMAIL_ADDRESS": "email address", "CREDIT_CARD": "card number",
             "IBAN_CODE": "IBAN", "US_SSN": "SSN", "IP_ADDRESS": "IP address"}
MODE_HELP = {
    "image": "A grid of thumbnails. Text files, documents and recordings appear as icons; click one to read it.",
    "text": "A list read through each item's text: text files, extracted document text, transcripts and image descriptions. "
            "Reviewing generated text counts toward the original file.",
}
KEYS = {
    "image": "Keys: 1/2/3 verdict + next · ←/→ or J/K move · ↑/↓ move a row · PgUp/PgDn page · Space or R reveal/blur · T tag · N note · "
             "scroll with the mouse",
    "text": "Keys: 1/2/3 verdict + next · ↑/↓, ←/→ or J/K move · PgUp/PgDn page · Tab next text · / find in text · P play/pause · "
            "Space or R reveal/blur · T tag · N note",
}
_TIMESTAMP = re.compile(r"\[\s*\d+(?:\.\d+)?s\]\s?")


def esc(s: object) -> str:
    return html.escape(str(s if s is not None else ""))


def icon_html(kind: str | None) -> str:
    return f'<i class="q-icon notranslate material-icons" aria-hidden="true">{KIND_ICON.get(kind or "other", "insert_drive_file")}</i>'


def model_tag(model: str | None) -> str:
    return (model or "").split("/")[-1].replace(":latest", "")


def human_size(n: int | None) -> str:
    if not n:
        return ""
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def marked_html(text: str, marks: list[tuple[int, int, str, dict | None]]) -> str:
    """HTML-escaped text with ranges wrapped in spans; overlapping ranges combine their classes and attributes."""
    n = len(text)
    marks = [(max(0, s), min(n, e), c, a) for s, e, c, a in marks if min(n, e) > max(0, s)]
    if not marks:
        return esc(text)
    cuts = sorted({0, n, *(m[0] for m in marks), *(m[1] for m in marks)})
    marks.sort(key=lambda m: m[0])
    out: list[str] = []
    active: list = []
    j = 0
    for a, b in zip(cuts, cuts[1:]):
        while j < len(marks) and marks[j][0] <= a:
            active.append(marks[j])
            j += 1
        active = [m for m in active if m[1] > a]
        seg = esc(text[a:b])
        if not active:
            out.append(seg)
            continue
        cls = " ".join(sorted({c for m in active for c in m[2].split()}))
        attrs: dict = {}
        for m in active:
            attrs.update(m[3] or {})
        at = "".join(f' title="{esc(v)}"' if k == "title" else f' data-{k}="{esc(v)}"' for k, v in attrs.items())
        out.append(f'<span class="{cls}"{at}>{seg}</span>')
    return "".join(out)


def word_marks(text: str, query: str | None, cls: str = "rb-find") -> list:
    """Marks for the words of a query (3+ letters) that appear literally in the text."""
    words = sorted({w.lower() for w in re.findall(r"\w{3,}", query or "")}, key=len, reverse=True)
    if not words:
        return []
    rx = re.compile("|".join(re.escape(w) for w in words), re.I)
    return [(m.start(), m.end(), cls, None) for m in rx.finditer(text)]


def locate(text: str, passage: str | None) -> tuple[int, int] | None:
    """Where a passage (the chunk Search Text matched: whitespace collapsed, may start mid-word) sits in the text."""
    words = (passage or "").strip().rstrip("…").split()[:80]
    if len(words) < 3:
        return None
    for ws in (words, words[:12]):
        m = re.search(r"\s+".join(re.escape(w) for w in ws), text)
        if m:
            return m.start(), m.end()
    return None


@ui.page("/review")
async def review_config(archive: int | None = None, tag: int | None = None, mode: str | None = None,
                        session: int | None = None, blur: int | None = None, blur_text: int | None = None) -> None:
    """session: start from that review's settings (its Configure button); blur / blur_text: its current display."""
    col = await frame("review", "Review", "Configure what to review, then work through it.")
    settings = {s["key"]: s["value"] for s in await api.get("/settings")}
    filters = await api.get("/review/filters")
    prev = None
    if session:
        try:
            prev = (await api.get(f"/review/sessions/{session}", status="all"))["session"]
        except api.ApiError:
            prev = None
    tool_jobs = [j for j in await api.get("/jobs", limit=30) if j["type"] == "tool" and j["status"] == "succeeded"]
    state = {
        "order": [f["key"] for f in filters],
        "on": {"unreviewed": True},
        "params": {},
        "mode": mode if mode in MODE_HELP else app.storage.user.get("review_mode", "image"),
        "textless": False,
    }
    if prev:  # carry the review's scope, mode, filters (order and parameters), stacking and display over
        used = [f["key"] for f in prev["filters"] if f["key"] in state["order"]]
        state["order"] = used + [k for k in state["order"] if k not in used]
        state["on"] = {k: True for k in used}
        state["params"] = {f["key"]: f["params"] for f in prev["filters"] if f.get("params")}
        state["mode"] = prev.get("mode") or "image"
        state["textless"] = bool((prev.get("options") or {}).get("include_textless"))
    with col:
        with card():
            ui.label("1. What to review").classes("text-lg font-bold")
            picker = ScopePicker("", narrow=True, hint="Verdicts (1 Relevant · 2 Second look · 3 Not relevant) belong to a case. Reviewing a data archive or a tag is browse-and-tag only.")
        with card():
            ui.label("2. Mode").classes("text-lg font-bold")
            ui.toggle({"image": "Images", "text": "Text"}, value=state["mode"], on_change=lambda e: set_mode(e.value)).props("no-caps")
            mode_help = ui.label(MODE_HELP[state["mode"]]).classes("text-sm rb-muted")
            textless_box = ui.column().classes("w-full gap-1")
        with card():
            ui.label("3. Display").classes("text-lg font-bold")
            blur = ui.switch("Blur + greyscale images", value=bool(settings.get("blur_default", True)) if blur is None else bool(blur))
            blur_text = ui.switch("Blur text", value=bool(settings.get("blur_text_default", False)) if blur_text is None else bool(blur_text))
            blur_text.set_visibility(state["mode"] == "text")
            stack = ui.switch("Stack duplicates instead of hiding them", value=bool(prev["stack"]) if prev else True, on_change=lambda _: refresh())
        with card():
            ui.label("4. Filters (applied in order)").classes("text-lg font-bold")
            flist = ui.column().classes("w-full gap-1")
            funnel = ui.label().classes("text-lg font-semibold mt-2")
        with ui.row().classes("w-full"):
            start_btn = ui.button("Prepare and start review", icon="play_arrow", on_click=lambda: start()).classes("rb-primary")
        prog = ui.column().classes("w-full")

    fmeta = {f["key"]: f for f in filters}

    def applies(k: str, scope: dict) -> bool:
        m = fmeta[k]
        return state["mode"] in m["modes"] and not (m["case_only"] and scope.get("kind") != "case")

    def chosen() -> list[dict]:
        out = []
        scope = picker.value() or {}
        for k in state["order"]:
            if not state["on"].get(k) or not applies(k, scope):
                continue
            item = {"key": k}
            if k in state["params"]:
                item["params"] = state["params"][k]
            out.append(item)
        return out

    def set_mode(m: str) -> None:
        state["mode"] = m
        app.storage.user["review_mode"] = m
        mode_help.text = MODE_HELP[m]
        blur_text.set_visibility(m == "text")
        ui.timer(0.01, refresh, once=True)

    def set_textless(v: bool) -> None:
        state["textless"] = v
        ui.timer(0.01, refresh, once=True)

    async def refresh():
        scope = picker.value()
        if not scope:
            return
        f = await api.post("/review/plan", {"scope": scope, "filters": chosen(), "mode": state["mode"], "include_textless": state["textless"]})
        steps = {s["key"]: s for s in f["steps"]}
        flist.clear()
        with flist:
            for i, k in enumerate(state["order"]):
                m = fmeta[k]
                if state["mode"] not in m["modes"]:
                    continue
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
        noun = "items" if state["mode"] == "text" else "files"
        funnel.text = f"{txt} {noun} to review" + ("" if all(s["ready"] for s in f["steps"]) else " (some filters need preparation first)")
        start_btn.text = "Start review" if all(s["ready"] for s in f["steps"]) else "Prepare and start review"
        textless_box.clear()
        tl = f.get("textless") or {}
        if state["mode"] == "text" and tl.get("n"):
            with textless_box:
                ui.label(f"{tl['n']:,} item(s) in scope have no text yet.").classes("text-sm text-amber-800")
                with ui.row().classes("gap-1 items-center"):
                    for h in tl["hints"]:
                        noun_k = KIND_LABEL.get(h["kind"], "file").lower() + ("s" if h["n"] != 1 else "")
                        ui.button(f"{h['title']} ({h['n']} {noun_k})", icon="auto_fix_high",
                                  on_click=lambda k=h["transform"]: ui.navigate.to(f"/transform/{k}")).props("flat dense no-caps color=primary")
                ui.checkbox("Include them in the review (shown as icons)", value=state["textless"], on_change=lambda e: set_textless(e.value))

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
        r = await api.post("/review/sessions", {"scope": scope, "filters": chosen(), "stack": stack.value, "mode": state["mode"],
                                                "include_textless": state["textless"]})
        q = f"?blur={int(blur.value)}&blur_text={int(blur_text.value)}"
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
    if prev and not preset:
        preset = prev["scope"]
    await picker.load(preset)


@ui.page("/review/session/{sid}")
async def review_session(sid: int, blur: int | None = None, blur_text: int | None = None, vias: str | None = None) -> None:
    """vias: kinds of text to show first ("Text from"), e.g. "Description" when opened right after Describe Images.
    blur / blur_text: as set in Configure; when opened straight from a link, the Settings defaults."""
    data = await api.get(f"/review/sessions/{sid}")
    sess = data["session"]
    mode = sess.get("mode") or "image"
    text_mode = mode == "text"
    browse_only = sess["browse_only"]
    if blur is None or blur_text is None:
        defaults = {s["key"]: s["value"] for s in await api.get("/settings")}
        if blur is None:
            blur = int(bool(defaults.get("blur_default", True)))
        if blur_text is None:
            blur_text = int(bool(defaults.get("blur_text_default", False)))
    col = await frame("review", None)
    col.classes(remove="max-w-7xl", add="max-w-[1680px]")
    state = {
        "status": "all" if browse_only else "unreviewed", "cur": 0, "blur": bool(blur), "blur_text": bool(blur_text),
        "revealed": set(), "seen": set(), "archives": None, "vias": [v for v in vias.split(",") if v] if vias else None,
        "size": int(app.storage.user.get("review_page_size", 48)),
        "tab": {}, "find": "", "find_i": 0, "pii": False, "token": 0,
    }
    if not browse_only and data["counts"]["unreviewed"] == 0:
        state["status"] = "all"
    shown: dict = {"it": None, "f": None}  # the item (and its file details) in the detail pane
    refs: dict = {}  # parts of the detail pane that are redrawn in place

    with col:
        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"Reviewing {sess['label']}").classes("text-2xl font-bold")
            raw(f'<span class="rb-chip">{"text" if text_mode else "images"}</span>')
            for f in sess["filters"]:
                raw(f'<span class="rb-chip">{f["key"].replace("_", " ")}</span>')
            if sess["stack"]:
                raw('<span class="rb-chip">stacked</span>')
            if browse_only:
                ui.badge("browse + tag only", color="grey")
            ui.space()
            ui.button("Configure", icon="tune", on_click=lambda: ui.navigate.to(
                f"/review?session={sid}&blur={int(state['blur'])}&blur_text={int(state['blur_text'])}")).props("outline")
            text_blur_btn = ui.button(on_click=lambda: toggle_text_blur()).props("outline") if text_mode else None
            blur_btn = ui.button(on_click=lambda: toggle_blur()).props("outline")
        bar_row = ui.row().classes("w-full items-center gap-3")
        with ui.row().classes("w-full no-wrap gap-4 items-start"):
            side = ui.column().classes("w-56 shrink-0 rb-card p-3 gap-1")
            with ui.column().classes("grow gap-2 min-w-0").style("scroll-margin-top: 72px") as center:
                pager = ui.row().classes("w-full items-center gap-2")
                if text_mode:
                    grid = ui.column().classes("w-full gap-2")
                else:
                    grid = ui.element("div").classes("w-full grid gap-2").style("grid-template-columns: repeat(auto-fill, minmax(150px,1fr));")
                pager_bottom = ui.row().classes("w-full items-center justify-center gap-2")
            # Stays in view beside the list or grid while that scrolls (its own scrollbar when taller than the window).
            detail = ui.column().classes(("w-[48%]" if text_mode else "w-[420px]") + " shrink-0 rb-card p-4 gap-2 no-wrap").style(
                "position: sticky; top: 72px; max-height: calc(100vh - 88px); overflow-y: auto")
        ui.label(KEYS[mode]).classes("text-xs rb-muted")
    # Space, the arrows (and in text mode Tab and /) drive the review, so stop the browser from also scrolling or
    # moving focus with them (except while typing in a field). The mouse wheel / trackpad still scrolls.
    prevent = [" ", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown"] + (["Tab", "/"] if text_mode else [])
    # A clicked button or checkbox keeps the focus, and Quasar buttons swallow Space; drop the focus after such a click
    # (outside dialogs) so the review keys keep working.
    ui.add_body_html(f"""<script>
    window.addEventListener('keydown', (e) => {{
      const t = e.target, tag = (t && t.tagName) || '';
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || (t && t.isContentEditable)) return;
      if ({prevent!r}.includes(e.key)) e.preventDefault();
    }}, {{capture: true}});
    document.addEventListener('click', (e) => {{
      const el = e.target.closest && e.target.closest('button, .q-btn, [role="checkbox"], .q-toggle');
      if (!el || el.closest('.q-dialog, .q-menu')) return;
      setTimeout(() => {{
        const a = document.activeElement;
        if (a && a !== document.body && !['INPUT', 'TEXTAREA', 'SELECT'].includes(a.tagName)) a.blur();
      }}, 0);
    }}, true);
    </script>""")

    def blur_labels() -> None:
        blur_btn.text = ("Image blur " if text_mode else "Blur ") + ("on" if state["blur"] else "off")
        if text_blur_btn is not None:
            text_blur_btn.text = "Text blur " + ("on" if state["blur_text"] else "off")

    async def reload():
        nonlocal data
        # None = no filter; an empty list = everything unticked (show nothing).
        arch = None if state["archives"] is None else ",".join(str(a) for a in state["archives"])
        vias = None if state["vias"] is None else ",".join(state["vias"])
        data = await api.get(f"/review/sessions/{sid}", status=state["status"], archives=arch, vias=vias)
        state["cur"] = min(state["cur"], max(0, len(data["items"]) - 1))
        render()

    def toggle_blur():
        state["blur"] = not state["blur"]
        blur_labels()
        render()

    def toggle_text_blur():
        state["blur_text"] = not state["blur_text"]
        blur_labels()
        render()

    # --- list / grid ---------------------------------------------------------------
    def row_html(it: dict) -> str:
        """A text-mode row: icon, name, which text it is read through, snippet (the matched passage for a search hit)."""
        hit = it.get("hit")
        tlist = it.get("texts") or []
        t = next((x for x in tlist if hit and x["sha"] == hit.get("text_sha")), tlist[0] if tlist else None)
        head = f'<span class="name">{esc(it["name"] or it["sha"][:16])}</span>'
        if t:
            head += f'<span class="rb-chip">{esc(t["label"])}</span>'
        if hit:
            head += f'<span class="rb-chip">match {hit["score"]:.2f}</span>'
        head += f'<span class="text-xs rb-muted">{esc(it["archive"])}</span>'
        if len(it["members"]) > 1:
            head += f'<span class="rb-badge">×{len(it["members"])}</span>'
        if it["verdict"]:
            name, vc = CAT[it["verdict"]]
            head += f'<span class="rb-vchip {vc}">{it["verdict"]} {name}{" ↻" if it["propagated"] else ""}</span>'
        if t:
            if hit and hit.get("snippet") and t["sha"] == hit.get("text_sha"):
                s = _TIMESTAMP.sub("", " ".join(hit["snippet"].split()))
                body = marked_html(s, word_marks(s, hit.get("query")))
            else:
                body = esc(t["snippet"])
            blurred = state["blur_text"] and it["sha"] not in state["revealed"]
            snip = f'<div class="rb-snip{" rb-blur-text" if blurred else ""}">{body or "<i>(empty)</i>"}</div>'
        else:
            hint = TEXT_TRANSFORM.get(it["media_kind"] or "")
            snip = f'<div class="rb-snip none">No text yet{" — run " + esc(hint[1]) if hint else ""}</div>'
        return f'{icon_html(it["media_kind"])}<div class="rb-row-main"><div class="rb-row-head">{head}</div>{snip}</div>'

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
            if text_mode and data.get("vias"):
                ui.label("TEXT FROM").classes("text-xs font-bold rb-muted mt-2")
                for v in data["vias"]:
                    on = state["vias"] is None or v["via"] in state["vias"]
                    ui.checkbox(f"{v['via']} ({v['n']})", value=on, on_change=lambda e, via=v["via"]: toggle_via(via, e.value)).classes("text-sm")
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
                elif text_mode and state["vias"] == []:
                    ui.label("No text sources selected. Tick one under Text from.").classes("rb-muted")
                else:
                    ui.label("Nothing to show. Switch to All to see decided items.").classes("rb-muted")
            for i, it in enumerate(items[start:start + size], start=start):
                if text_mode:
                    with ui.element("div").classes("rb-row" + (" cur" if i == state["cur"] else "")).on("click", lambda i=i: select(i)):
                        raw(row_html(it)).classes("rb-row-inner")
                    continue
                cls = "rb-tile" + (" cur" if i == state["cur"] else "")
                with ui.element("div").classes(cls).on("click", lambda i=i: select(i)):
                    if it["media_kind"] == "image":
                        blur_cls = "rb-blur" if state["blur"] and it["sha"] not in state["revealed"] else ""
                        raw(f'<img src="{api.thumb(it["sha"])}" class="{blur_cls}" loading="lazy">')
                    else:  # text, documents and recordings are read, not looked at: an icon, not a thumbnail
                        kind = it["media_kind"] or "other"
                        raw(f'<div class="rb-icon-tile">{icon_html(kind)}<div class="k">{KIND_LABEL.get(kind, "File")}</div>'
                            f'<div class="n">{esc(it["name"])}</div></div>')
                    if len(it["members"]) > 1:
                        raw(f'<span class="rb-badge">×{len(it["members"])}</span>')
                    if it["verdict"]:
                        name, vc = CAT[it["verdict"]]
                        raw(f'<span class="rb-vchip {vc}">{it["verdict"]} {name}{" ↻" if it["propagated"] else ""}</span>')
        ui.timer(0.01, render_detail, once=True)

    # --- detail pane / reader ----------------------------------------------------
    async def render_detail():
        state["token"] += 1
        tok = state["token"]
        items = data["items"]
        if not items:
            detail.clear()
            shown["it"] = shown["f"] = None
            return
        it = items[state["cur"]]
        try:
            f = await api.get(f"/files/{it['sha']}", case_id=sess["case_id"], with_text=True)
        except api.ApiError as e:
            if tok == state["token"]:
                detail.clear()
                with detail:
                    ui.label(f"Could not load this item: {e.detail}").classes("text-sm text-red-700")
            return
        if tok != state["token"]:
            return  # the selection moved on while this loaded
        shown["it"], shown["f"] = it, f
        refs.clear()
        detail.clear()
        with detail:
            draw_detail(it, f)

    def draw_detail(it: dict, f: dict) -> None:
        kind = f["media_kind"]
        if kind == "image" and not text_mode:
            draw_source(it, f)
            ui.label(it["name"]).classes("font-semibold break-all")
        else:
            with ui.row().classes("items-center gap-2 no-wrap w-full"):
                raw(icon_html(kind))
                ui.label(it["name"] or it["sha"][:16]).classes("font-semibold break-all")
            meta = [KIND_LABEL.get(kind, "File"), it["archive"] or ""]
            if f.get("duration_s"):
                meta.append(f"{int(f['duration_s'] // 60)}:{int(f['duration_s'] % 60):02d}")
            if f.get("size"):
                meta.append(human_size(f["size"]))
            ui.label(" · ".join(m for m in meta if m)).classes("text-xs rb-muted -mt-2")
            draw_source(it, f)
        refs["texts"] = ui.column().classes("w-full gap-2")
        draw_texts()
        if len(it["members"]) > 1:
            ui.label(f"Stack of {len(it['members'])} near-duplicates; a verdict here applies to the stack (individually overridable).").classes("text-xs text-amber-800")
        if len(f["copies"]) > 1:
            ui.label(f"{len(f['copies'])} identical copies in {len({c['label'] for c in f['copies']})} archive(s)").classes("text-xs rb-muted")
        if text_mode:  # in the reader the decision comes right after the text; file facts below
            draw_tag_and_verdict(it, f)
            file_facts(f)
        else:
            file_facts(f)
            draw_tag_and_verdict(it, f)

    def draw_source(it: dict, f: dict) -> None:
        """The evidence itself: the image (blurred until revealed), a player, or a button to open the original."""
        kind, sha = f["media_kind"], it["sha"]
        refs["media"] = None
        if kind == "image":
            revealed = not state["blur"] or sha in state["revealed"]
            extra = ";max-height:320px;object-fit:contain;background:#e2e8f0" if text_mode else ""
            raw(f'<img src="{api.full(sha)}" class="{"" if revealed else "rb-blur"}" style="width:100%;border-radius:8px{extra}">').on(
                "click", lambda: reveal())
            if not revealed:
                ui.label("Click or press Space to reveal").classes("text-xs rb-muted")
        elif kind in ("audio", "video"):
            hidden = kind == "video" and state["blur"] and sha not in state["revealed"]
            with ui.element("div").classes("w-full" + (" rb-blur" if hidden else "")):
                media = (ui.audio if kind == "audio" else ui.video)(api.full(sha)).classes("w-full")
            media.on("play", lambda: state["seen"].add(sha))
            refs["media"] = media
        elif kind == "document":
            ui.button("Open original", icon="open_in_new", on_click=lambda: open_original(sha)).props("flat dense no-caps color=primary")

    def draw_texts() -> None:
        box, it, f = refs.get("texts"), shown["it"], shown["f"]
        if box is None or it is None:
            return
        box.clear()
        tx = f.get("texts") or []
        kind, sha = f["media_kind"], it["sha"]
        refs["body"] = refs["text"] = refs["find"] = refs["count"] = None
        with box:
            if not tx:
                if kind in TEXT_TRANSFORM and (text_mode or kind != "image"):
                    key, title = TEXT_TRANSFORM[kind]
                    with ui.row().classes("items-center gap-2"):
                        ui.label("No text yet.").classes("text-sm rb-muted")
                        ui.button(f"Run {title}", icon="auto_fix_high", on_click=lambda: ui.navigate.to(f"/transform/{key}")).props(
                            "flat dense no-caps color=primary")
                return
            if kind == "image" and not text_mode:  # image review: the description is secondary
                with ui.expansion(tx[0]["label"], icon="notes").classes("w-full text-sm").props("dense"):
                    ui.html(esc(tx[0].get("text", "")), sanitize=False).classes("rb-reader-text w-full")
                return
            sel = tab_of(sha, tx)
            t = tx[sel]
            if t["via"] == OWN_TEXT:
                state["seen"].add(sha)  # the evidence's own text was read
            if len(tx) > 1:
                with ui.row().classes("gap-1 items-center"):
                    for i, tt in enumerate(tx):
                        b = ui.button(tt["label"], on_click=lambda i=i: select_tab(i)).props("no-caps dense" + ("" if i == sel else " outline"))
                        if i == sel:
                            b.classes("rb-primary")
            else:
                ui.label(t["label"].upper()).classes("text-xs font-bold rb-muted")
            if t.get("model"):
                ui.label(f"Generated by {model_tag(t['model'])}" + (f" · {t['archive']}" if t.get("archive") else "")).classes("text-xs rb-muted -mt-1")
            with ui.row().classes("w-full items-center gap-1 no-wrap"):
                find = ui.input(placeholder="Find in text ( / )", value=state["find"], on_change=lambda e: set_find(e.value or "")).props(
                    "dense outlined clearable debounce=250").classes("grow")
                find.on("keydown.enter", lambda: find_step(1))
                find.on("keydown.esc", lambda: find.run_method("blur"))
                count = ui.label().classes("text-xs rb-muted w-16 text-right")
                ui.button(icon="keyboard_arrow_up", on_click=lambda: find_step(-1)).props("flat dense round size=sm")
                ui.button(icon="keyboard_arrow_down", on_click=lambda: find_step(1)).props("flat dense round size=sm")
            pii = t.get("pii") or {}
            if pii.get("counts"):
                with ui.row().classes("items-center gap-2"):
                    ui.switch("Highlight personal identifiers", value=state["pii"], on_change=lambda e: set_pii(e.value)).props("dense")
                    ui.label(" · ".join(f"{n} {PII_NAMES.get(k, k.lower())}{'s' if n != 1 else ''}" for k, n in pii["counts"].items())).classes(
                        "text-xs rb-muted")
            blurred = state["blur_text"] and sha not in state["revealed"]
            body = ui.html("", sanitize=False).classes("rb-reader-text w-full" + (" mono" if t.get("mono") else "") + (" rb-blur-text" if blurred else ""))
            if t.get("truncated"):
                ui.label(f"Showing the first {len(t['text']):,} of {t['total']:,} characters.").classes("text-xs rb-muted")
        refs.update(body=body, text=t, find=find, count=count)
        draw_body(scroll=True)
        if t.get("timestamps") and refs.get("media") is not None:
            ui.run_javascript(f"""setTimeout(() => {{
              const c = getHtmlElement({body.id}); if (!c || c.dataset.rbTs) return; c.dataset.rbTs = '1';
              c.addEventListener('click', (e) => {{
                const s = e.target.closest('[data-t]'); if (!s) return;
                const r = getHtmlElement({refs['media'].id});
                const m = r && (r.matches('audio, video') ? r : r.querySelector('audio, video'));
                if (m) {{ m.currentTime = parseFloat(s.dataset.t); m.play(); }}
              }});
            }}, 80)""")

    def tab_of(sha: str, tx: list[dict]) -> int:
        """The text shown for an item: the one picked, else the first of the kinds ticked under Text from."""
        if sha in state["tab"]:
            return min(state["tab"][sha], len(tx) - 1)
        if state["vias"]:
            return next((i for i, t in enumerate(tx) if t["via"] in state["vias"]), 0)
        return 0

    def hit_passage(it: dict, t: dict) -> tuple[int, int] | None:
        """The passage a Search Text run matched in this text (from the review's run, or any run in the case)."""
        h = it.get("hit") or {}
        snip = h.get("snippet") if h.get("text_sha") == t["sha"] else None
        if not snip:
            snip = next((fb["snippet"] for fb in (shown["f"] or {}).get("found_by") or [] if fb.get("sha256") == t["sha"] and fb.get("snippet")), None)
        return locate(t.get("text") or "", snip) if snip else None

    def draw_body(scroll: bool = False) -> None:
        body, t, it = refs.get("body"), refs.get("text"), shown["it"]
        if body is None or t is None:
            return
        text = t.get("text") or ""
        marks: list = []
        if t.get("timestamps"):
            marks += [(m.start(), m.end(), "rb-ts", {"t": m.group(1)}) for m in re.finditer(r"^\[\s*(\d+(?:\.\d+)?)s\]", text, re.M)]
        hit = hit_passage(it, t)
        if hit:
            marks.append((hit[0], hit[1], "rb-hit", None))
        if state["pii"]:
            marks += [(s, e, "rb-pii", {"title": PII_NAMES.get(k, k)}) for s, e, k in (t.get("pii") or {}).get("spans", [])]
        q, n = state["find"], 0
        if len(q) >= 2:
            found = [(m.start(), m.end()) for m in re.finditer(re.escape(q), text, re.I)][:2000]
            n = len(found)
            if n:
                cur_i = state["find_i"] % n
                marks += [(s, e, "rb-find" + (" rb-find-cur" if j == cur_i else ""), None) for j, (s, e) in enumerate(found)]
        body.set_content(marked_html(text, marks))
        if refs.get("count") is not None:
            refs["count"].text = f"{state['find_i'] % n + 1} of {n}" if n else ("none" if len(q) >= 2 else "")
        if scroll or n:
            ui.run_javascript(f"setTimeout(() => {{ const c = getHtmlElement({body.id}); if (!c) return;"
                              " const t = c.querySelector('.rb-find-cur') || c.querySelector('.rb-hit');"
                              " if (t) c.scrollTop = Math.max(0, t.offsetTop - c.clientHeight / 3); }, 60)")

    def draw_tag_and_verdict(it: dict, f: dict) -> None:
        with ui.row().classes("items-center gap-1"):
            ui.button("+ Tag", on_click=lambda: tag_dialog(it["members"], reload)).props("flat dense color=primary")
        if browse_only:
            return
        ui.label("VERDICT").classes("text-xs font-bold rb-muted")
        v = f.get("verdict") or {}
        with ui.row().classes("gap-1"):
            for k, (name, _vc) in CAT.items():
                b = ui.button(f"{k} {name}", on_click=lambda k=k: verdict(k)).props("no-caps dense" + ("" if v.get("category") == k else " outline"))
                if v.get("category") == k:
                    b.classes("rb-primary")
            if v:
                ui.button(icon="backspace", on_click=lambda: clear_verdict()).props("flat dense round").tooltip("Clear verdict")
        if v.get("propagated_from"):
            ui.label(f"Propagated from the stack representative {v['propagated_from'][:12]}… — set a verdict here to override.").classes("text-xs text-amber-800")
        elif v.get("basis_text"):
            ui.label(v["basis_text"]).classes("text-xs text-slate-600")
        note = ui.textarea("Add a note…", value=v.get("note") or "").props("outlined autogrow").classes("w-full")
        state["note_el"] = note
        ui.button("Save note", on_click=lambda: save_note(note.value)).props("flat dense color=primary")
        if v.get("reviewer") or v.get("decided_at"):
            ui.label(f"{v.get('reviewer') or 'unknown reviewer'} · {str(v.get('decided_at'))[:16].replace('T', ' ')}").classes("text-xs rb-muted")

    def set_find(v: str) -> None:
        state["find"], state["find_i"] = v, 0
        draw_body()

    def find_step(d: int) -> None:
        if len(state["find"]) >= 2:
            state["find_i"] += d
            draw_body()

    def select_tab(i: int) -> None:
        it = shown["it"]
        if it is not None:
            state["tab"][it["sha"]] = i
            state["find_i"] = 0
            draw_texts()

    def set_pii(v: bool) -> None:
        state["pii"] = v
        draw_body()

    async def open_original(sha: str) -> None:
        try:
            p = await api.get(f"/files/{sha}/path")
        except api.ApiError as e:
            ui.notify(e.detail, type="warning")
            return
        open_file(p["path"])
        state["seen"].add(sha)

    def basis_of(it: dict, f: dict) -> dict:
        """What the reviewer decided from: the image itself, or a text (and whether the evidence itself was checked)."""
        kind, sha = f["media_kind"], it["sha"]
        tx = f.get("texts") or []
        image_seen = not state["blur"] or sha in state["revealed"]
        if kind == "image" and (not text_mode or not tx):
            return {"via": "image", "source_kind": "image", "source_viewed": image_seen}
        if not tx:
            return {"via": kind, "source_kind": kind, "source_viewed": sha in state["seen"]}
        t = tx[tab_of(sha, tx)]
        if t["via"] == OWN_TEXT:
            return {"via": OWN_TEXT, "source_kind": "text", "source_viewed": True}
        seen = sha in state["seen"] or (kind == "image" and image_seen)
        return {"via": t["via"], "model": t.get("model"), "source_kind": kind, "source_viewed": seen}

    # --- navigation and actions -------------------------------------------------------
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
        state["find_i"] = 0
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

    async def toggle_via(via: str, on: bool):
        vs = [v["via"] for v in data.get("vias") or []] if state["vias"] is None else list(state["vias"])
        if on and via not in vs:
            vs.append(via)
        if not on and via in vs:
            vs.remove(via)
        state["vias"] = vs
        state["cur"] = 0
        await reload()

    async def verdict(k: int):
        items = data["items"]
        if not items or browse_only:
            return
        it = items[state["cur"]]
        f = shown["f"] if shown["it"] is not None and shown["it"]["sha"] == it["sha"] else await api.get(f"/files/{it['sha']}", case_id=sess["case_id"])
        await api.put("/verdicts", {"case_id": sess["case_id"], "sha256": it["sha"], "category": k, "members": it["members"], "basis": basis_of(it, f)})
        ui.notify(f"{k} {CAT[k][0]}", position="bottom", timeout=800)
        if state["status"] != "unreviewed":
            state["cur"] = min(state["cur"] + 1, len(items) - 1)
        await reload()  # in Unreviewed the decided item leaves the list; the cursor stays → next item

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
            if k in ("ArrowDown", "ArrowUp") and not text_mode:  # one grid row
                step = int(await ui.run_javascript(
                    f"getComputedStyle(getHtmlElement({grid.id})).gridTemplateColumns.split(' ').length") or 1)
            if k in ("ArrowLeft", "k", "K", "ArrowUp"):
                step = -step
            new = state["cur"] + step
            if 0 <= new < len(items):
                state["cur"] = new
                state["find_i"] = 0
                render()
                ui.run_javascript("setTimeout(() => { const el = document.querySelector('.rb-tile.cur, .rb-row.cur');"
                                  " if (el) { el.style.scrollMarginTop = '72px'; el.scrollIntoView({block: 'nearest'}); } }, 50)")
        elif k in ("PageDown", "PageUp"):
            goto_page(1 if k == "PageDown" else -1)
        elif k in (" ", "Space", "r", "R"):
            reveal()
        elif k in ("t", "T") and items:
            await tag_dialog(items[state["cur"]]["members"], reload)
        elif k in ("n", "N") and state.get("note_el") is not None:
            state["note_el"].run_method("focus")
        elif k == "/" and refs.get("find") is not None:
            refs["find"].run_method("focus")
        elif k == "Tab" and text_mode and shown["it"] is not None:
            n = len((shown["f"] or {}).get("texts") or [])
            if n > 1:
                cur_tab = tab_of(shown["it"]["sha"], (shown["f"] or {}).get("texts") or [])
                select_tab((cur_tab + (-1 if e.modifiers.shift else 1)) % n)
        elif k in ("p", "P") and refs.get("media") is not None:
            ui.run_javascript(f"(() => {{ const r = getHtmlElement({refs['media'].id});"
                              " const m = r && (r.matches('audio, video') ? r : r.querySelector('audio, video'));"
                              " if (m) { m.paused ? m.play() : m.pause(); } })()")

    ui.keyboard(on_key=on_key, ignore=["input", "select", "textarea"])
    blur_labels()
    await reload()

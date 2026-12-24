"""Shared UI pieces: browse dialog, scope picker, job progress, preparation dialog, results grid, tagging."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import app, ui

from frontend.workspace import client as api
from frontend.workspace.shell import active_case_id, fmt_eta, page_dialog, raw

KIND_LABEL = {"case": "Case", "archive": "Data archive", "tag": "Tag"}


# ---------------------------------------------------------------------------
# File / folder browsing (server-side listing; backend and UI run on this machine)
# ---------------------------------------------------------------------------
def _last_browse_dir() -> str:
    """The folder the file browser last showed (per user, survives reloads); home on first use."""
    try:
        return app.storage.user.get("last_browse_dir") or "~"
    except RuntimeError:  # no user storage outside a page context
        return "~"


def _remember_browse_dir(path: str) -> None:
    try:
        app.storage.user["last_browse_dir"] = path
    except RuntimeError:
        pass


async def browse(on_pick: Callable[[str], Any], mode: str = "dir", start: str | None = None, exts: tuple[str, ...] = ()) -> None:
    state = {"path": start or _last_browse_dir()}
    with page_dialog() as dlg, ui.card().classes("w-[720px] max-w-[95vw]"):
        ui.label("Select folder" if mode == "dir" else "Select file").classes("text-lg font-bold")
        loc = ui.label().classes("font-mono text-sm rb-muted")
        lst = ui.column().classes("w-full gap-0 max-h-[50vh] overflow-auto")

        async def show(path: str) -> None:
            try:
                d = await api.get("/fs/list", path=path, files=(mode == "file"))
            except api.ApiError as e:
                ui.notify(e.detail, type="warning")
                return
            state["path"] = d["path"]
            _remember_browse_dir(d["path"])
            loc.text = d["path"]
            lst.clear()
            with lst:
                if d["parent"]:
                    ui.button(".. (parent folder)", icon="arrow_upward", on_click=lambda p=d["parent"]: show(p)).props("flat dense no-caps align=left").classes("w-full")
                for name in d["dirs"]:
                    full = d["path"].rstrip("/") + "/" + name
                    with ui.row().classes("w-full items-center"):
                        ui.button(name, icon="folder", on_click=lambda p=full: show(p)).props("flat dense no-caps align=left").classes("grow")
                        if mode == "dir":
                            ui.button("Select", on_click=lambda p=full: (on_pick(p), dlg.close())).props("flat dense color=primary")
                for name in d["files"]:
                    if exts and not name.lower().endswith(exts):
                        continue
                    full = d["path"].rstrip("/") + "/" + name
                    ui.button(name, icon="description", on_click=lambda p=full: (on_pick(p), dlg.close())).props("flat dense no-caps align=left").classes("w-full")

        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat")
            if mode == "dir":
                ui.button("Select this folder", on_click=lambda: (on_pick(state["path"]), dlg.close())).classes("rb-primary")
    await show(state["path"])
    dlg.open()


def path_input(label: str, mode: str | Callable[[], str] = "dir", exts: tuple[str, ...] = (), on_change: Callable | None = None) -> ui.input:
    def _mode() -> str:
        return mode() if callable(mode) else mode

    with ui.row().classes("w-full items-center gap-2 no-wrap"):
        inp = ui.input(label).props("outlined").classes("grow")
        if on_change:
            inp.on("blur", lambda _: on_change())
        ui.button("Clear", on_click=lambda: (inp.set_value(""), on_change() if on_change else None)).classes("rb-primary")

        def picked(p: str) -> None:
            inp.set_value(p)
            if on_change:
                on_change()

        ui.button("Browse", on_click=lambda: browse(picked, _mode(), exts=exts)).classes("rb-primary")
    return inp


# ---------------------------------------------------------------------------
# Scope picker: Run on Case | Data archive | Tag
# ---------------------------------------------------------------------------
class ScopePicker:
    def __init__(self, label: str = "Run on", narrow: bool = False, kinds: tuple[str, ...] = ("case", "archive", "tag"),
                 on_change: Callable[[], Awaitable[None] | None] | None = None, hint: str | None = None):
        self.narrow = narrow
        self.kinds = kinds
        self.on_change = on_change
        self.cases: list[dict] = []
        self.archives: list[dict] = []
        self.tags: list[dict] = []
        with ui.column().classes("w-full gap-2"):
            ui.label(label).classes("font-semibold")
            self.toggle = ui.toggle({k: KIND_LABEL[k] for k in kinds}, value=kinds[0], on_change=lambda _: self._render()).props("no-caps")
            if hint:
                ui.label(hint).classes("text-sm rb-muted")
            self.body = ui.column().classes("w-full gap-2")
            self.summary = ui.label().classes("text-sm rb-muted")
        self.case_sel = self.arch_sel = self.tag_sel = self.narrow_tag = self.narrow_arch = None

    async def load(self, preset: dict | None = None) -> None:
        self.cases = await api.get("/cases")
        self.archives = await api.get("/archives")
        self.tags = await api.get("/tags")
        if preset:
            self.toggle.value = preset["kind"]
        elif not self.cases and "archive" in self.kinds:
            self.toggle.value = "archive"
        self._preset = preset
        self._render()

    def _render(self) -> None:
        self.body.clear()
        kind = self.toggle.value
        preset = getattr(self, "_preset", None) or {}
        with self.body:
            if kind == "case":
                opts = {c["id"]: c["case_number"] for c in self.cases}
                val = preset.get("id") if preset.get("kind") == "case" else active_case_id()
                if val not in opts:
                    val = next(iter(opts), None)
                self.case_sel = ui.select(opts, value=val, label="Case", on_change=lambda _: self._changed()).props("outlined").classes("w-80")
                if not opts:
                    ui.label("No cases yet — create one under Cases, or pick a data archive.").classes("text-sm text-amber-700")
                if self.narrow:
                    with ui.row().classes("w-full gap-2"):
                        tag_opts = {0: "— all files —", **{t["id"]: t["name"] for t in self.tags}}
                        self.narrow_tag = ui.select(tag_opts, value=preset.get("tag_id") or 0, label="Narrow to tag (optional)", on_change=lambda _: self._changed()).props("outlined").classes("w-72")
                        keep = set(preset.get("archives") or [])  # e.g. the derived archives a Transform run made
                        arch_opts = {a["id"]: ("↳ " if a["parent_archive_id"] else "") + a["label"] for a in self.archives
                                     if a["parent_archive_id"] is None or a["id"] in keep}
                        self.narrow_arch = ui.select(arch_opts, value=preset.get("archives") or [], multiple=True, label="Only these archives (optional)", on_change=lambda _: self._changed()).props("outlined use-chips").classes("w-96")
            elif kind == "archive":
                opts = {a["id"]: ("↳ " if a["parent_archive_id"] else "") + a["label"] for a in self.archives}
                val = preset.get("id") if preset.get("kind") == "archive" else next(iter(opts), None)
                self.arch_sel = ui.select(opts, value=val, label="Data archive", on_change=lambda _: self._changed()).props("outlined").classes("w-[28rem]")
            else:
                opts = {t["id"]: f"{t['name']} ({t['n_files']})" for t in self.tags}
                val = preset.get("id") if preset.get("kind") == "tag" else next(iter(opts), None)
                self.tag_sel = ui.select(opts, value=val, label="Tag", on_change=lambda _: self._changed()).props("outlined").classes("w-80")
                if not opts:
                    ui.label("No tags yet — tag results in Investigate or Review.").classes("text-sm text-amber-700")
        self._changed()

    def value(self) -> dict | None:
        kind = self.toggle.value
        if kind not in self.kinds:  # nothing chosen
            return None
        if kind == "case":
            if not self.case_sel or not self.case_sel.value:
                return None
            s: dict = {"kind": "case", "id": int(self.case_sel.value)}
            if self.narrow and self.narrow_tag and self.narrow_tag.value:
                s["tag_id"] = int(self.narrow_tag.value)
            if self.narrow and self.narrow_arch and self.narrow_arch.value:
                s["archives"] = [int(a) for a in self.narrow_arch.value]
            return s
        sel = self.arch_sel if kind == "archive" else self.tag_sel
        if not sel or not sel.value:
            return None
        return {"kind": kind, "id": int(sel.value)}

    def _changed(self) -> None:
        ui.timer(0.01, self._refresh_summary, once=True)

    async def _refresh_summary(self) -> None:
        s = self.value()
        if not s:
            self.summary.text = ""
        else:
            d = await api.post("/scope/summary", s)
            kinds = ", ".join(f"{v} {k}" for k, v in sorted(d["by_kind"].items(), key=lambda kv: -kv[1]))
            self.summary.text = f"{d['label']}: {d['n_archives']} data archive(s), {d['n_files']:,} files" + (f" ({kinds})" if kinds else "")
        if self.on_change:
            r = self.on_change()
            if hasattr(r, "__await__"):
                await r


# ---------------------------------------------------------------------------
# Job progress (grouped steps, n/total, ETA, cancel)
# ---------------------------------------------------------------------------
class JobProgress:
    def __init__(self, job_id: int, on_done: Callable[[dict], Any] | None = None, compact: bool = False):
        self.job_id = job_id
        self.on_done = on_done
        self.compact = compact
        self.done_called = False
        self.box = ui.column().classes("w-full gap-1")
        self.timer = ui.timer(1.0, self.refresh)

    async def refresh(self) -> None:
        try:
            j = await api.get(f"/jobs/{self.job_id}")
        except Exception:  # noqa: BLE001
            return
        self.render(j)
        if j["status"] not in ("queued", "running") and not self.done_called:
            self.done_called = True
            self.timer.deactivate()
            if self.on_done:
                r = self.on_done(j)
                if hasattr(r, "__await__"):
                    await r

    def render(self, j: dict) -> None:
        self.box.clear()
        with self.box:
            with ui.row().classes("w-full items-center"):
                ui.label(j["title"]).classes("font-semibold")
                ui.badge(j["status"], color={"succeeded": "green", "failed": "red", "canceled": "grey", "running": "primary"}.get(j["status"], "grey"))
                ui.space()
                remaining = sum((s["eta_s"] or 0) for s in j["steps"] if s["status"] in ("pending", "running"))
                if j["status"] == "running" and remaining:
                    ui.label(f"≈ {fmt_eta(remaining)} left").classes("text-sm rb-muted")
                if j["status"] in ("queued", "running"):
                    ui.button("Cancel", on_click=lambda: api.post(f"/jobs/{self.job_id}/cancel")).props("flat dense color=red")
            group = None
            for s in j["steps"]:
                if s["group_label"] and s["group_label"] != group:
                    group = s["group_label"]
                    ui.label(group.upper()).classes("text-xs font-bold tracking-wide rb-muted mt-2")
                with ui.row().classes("w-full items-center gap-3 no-wrap"):
                    icon = {"done": "check_circle", "running": "autorenew", "failed": "error", "skipped": "remove_circle_outline"}.get(s["status"], "radio_button_unchecked")
                    color = {"done": "text-green-600", "running": "text-[#881c1c] animate-spin", "failed": "text-red-600"}.get(s["status"], "text-slate-400")
                    ui.icon(icon).classes(color)
                    ui.label(s["label"]).classes("w-72 text-sm")
                    frac = (s["done"] / s["total"]) if s["total"] else (1.0 if s["status"] == "done" else 0.0)
                    ui.linear_progress(value=frac, show_value=False).classes("grow").props("rounded size=8px color=primary")
                    ui.label(f"{s['done']}/{s['total']}" if s["total"] else "").classes("text-sm w-16 text-right")
                    ui.label(fmt_eta(s["eta_s"]) if s["status"] in ("pending", "running") and s["eta_s"] else "").classes("text-xs rb-muted w-14")
                if s["detail"] and not self.compact:
                    ui.label(s["detail"]).classes("text-xs rb-muted ml-9 -mt-1")
            if j["status"] == "failed" and j.get("error"):
                ui.label(j["error"].splitlines()[0][:300]).classes("text-sm text-red-700")


# ---------------------------------------------------------------------------
# Preparation dialog ("Some preparation will run first")
# ---------------------------------------------------------------------------
def prep_dialog(plan: dict, tool_title: str, on_run: Callable[[], Any], tool_eta_s: float = 5.0,
                heading: str | None = None, intro: str | None = None, group_prefix: str = "PREPARING", then: bool = True) -> None:
    """Confirm a composite job. The defaults word it as preparation before a tool; Transform passes its own wording."""
    total = (plan.get("prep_eta_s") or plan.get("total_eta_s") or 0) + tool_eta_s
    with page_dialog() as dlg, ui.card().classes("w-[680px] max-w-[95vw]"):
        ui.label(heading or "Some preparation will run first").classes("text-xl font-bold")
        ui.label(intro or (
            f"{tool_title} needs data that hasn't been computed for every file in {plan.get('scope_label', 'this scope')} yet. "
            "It is computed once, kept, and reused by every later tool, filter and export."
        )).classes("text-sm rb-muted")
        for g in plan.get("groups", []):
            label = g["archive"]["label"] if "archive" in g else g.get("label")
            ui.label(f"{group_prefix} {label.upper()}".strip()).classes("text-xs font-bold tracking-wide rb-muted mt-2")
            for s in g.get("steps", []):
                with ui.row().classes("w-full items-center"):
                    ui.icon("schedule").classes("text-[#881c1c]")
                    ui.label(f"{s['label']} — {s['missing']:,} file(s)").classes("grow")
                    ui.label(f"≈ {fmt_eta(s['eta_s'])}").classes("rb-muted")
            for r in g.get("ready", []):
                with ui.row().classes("w-full items-center"):
                    ui.icon("check_circle").classes("text-green-600")
                    ui.label(f"{r['label']} — ready").classes("grow rb-muted")
        if plan.get("unavailable"):
            ui.label("NOT AVAILABLE").classes("text-xs font-bold tracking-wide text-red-700 mt-2")
            for u in plan["unavailable"]:
                ui.label(f"{u['label']}: {u['reason']}").classes("text-sm text-red-700")
        if then:
            with ui.row().classes("w-full items-center mt-2"):
                ui.icon("play_arrow").classes("text-slate-500")
                ui.label(f"Then: {tool_title}").classes("grow")
        if plan.get("rough"):
            ui.label("Estimates are rough until RescueBox has timed these steps on this computer.").classes("text-xs rb-muted")
        with ui.row().classes("w-full justify-end mt-2"):
            ui.button("Cancel", on_click=dlg.close).props("flat")

            async def go():
                dlg.close()
                r = on_run()
                if hasattr(r, "__await__"):
                    await r

            ui.button(f"Run all (≈ {fmt_eta(total)})", on_click=go).classes("rb-primary")
    dlg.open()


# ---------------------------------------------------------------------------
# Tagging
# ---------------------------------------------------------------------------
async def tag_dialog(shas: list[str], on_done: Callable[[], Any] | None = None, tag: int | None = None, on_tag: Callable[[int, list[str]], Any] | None = None) -> None:
    """tag: the existing tag offered first. on_tag: awaited with the tag's id and the files that didn't have it yet, before on_done."""
    if not shas:
        ui.notify("Select files first", type="warning")
        return
    tags = await api.get("/tags")
    with page_dialog() as dlg, ui.card().classes("w-[520px]"):
        ui.label(f"Tag {len(shas)} file(s)").classes("text-xl font-bold")
        sel = ui.select({t["id"]: t["name"] for t in tags}, label="Existing tag", with_input=True, value=tag if any(t["id"] == tag for t in tags) else None).props("outlined clearable").classes("w-full")
        new = ui.input("…or a new tag").props("outlined").classes("w-full")
        ui.label(
            "Tags belong to files, not to a job: they show up in Review, filters and exports, in any case that holds the file."
        ).classes("text-sm rb-muted")

        async def apply():
            name = None
            if new.value.strip():
                t = await api.post("/tags", {"name": new.value.strip()})
                tid, name = t["id"], t["name"]
            elif sel.value:
                tid = sel.value
                name = next(t["name"] for t in tags if t["id"] == tid)
            else:
                ui.notify("Choose or type a tag", type="warning")
                return
            r = await api.post(f"/tags/{tid}/files", {"sha256s": shas})
            dlg.close()
            ui.notify(f"{len(shas)} file(s) tagged '{name}'", type="positive")
            if on_tag:
                await on_tag(tid, r["new"])
            if on_done:
                r = on_done()
                if hasattr(r, "__await__"):
                    await r

        new.on("keydown.enter", apply)
        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat")
            ui.button("Tag", on_click=apply).classes("rb-primary")
    dlg.open()


# ---------------------------------------------------------------------------
# Results grid (blur + greyscale by default, select, tag)
# ---------------------------------------------------------------------------
class ResultGrid:
    def __init__(self, rows: list[dict], blur: bool = True, case_id: int | None = None):
        self.rows = rows
        self.blur = blur
        self.case_id = case_id
        self.selected: set[str] = set()
        self.revealed: set[str] = set()
        with ui.row().classes("w-full items-center gap-2"):
            self.count = ui.label().classes("font-semibold")
            ui.space()
            ui.switch("Blur", value=blur, on_change=lambda e: self._set_blur(e.value))
            ui.button("Select all", on_click=self.select_all).props("flat no-caps")
            ui.button("Clear", on_click=lambda: (self.selected.clear(), self.render())).props("flat no-caps")
            ui.button("Tag selected", icon="sell", on_click=lambda: tag_dialog(sorted(self.selected), self._after_tag)).classes("rb-primary")
        self.grid = ui.element("div").classes("w-full grid gap-3").style("grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));")
        self.render()

    def _set_blur(self, v: bool) -> None:
        self.blur = v
        self.render()

    def select_all(self) -> None:
        self.selected = {r["sha256"] for r in self.rows}
        self.render()

    async def _after_tag(self) -> None:
        self.selected.clear()
        self.render()

    def toggle(self, sha: str) -> None:
        self.selected.symmetric_difference_update({sha})
        self.render()

    def render(self) -> None:
        self.count.text = f"{len(self.rows)} result(s) · {len(self.selected)} selected"
        self.grid.clear()
        with self.grid:
            for r in self.rows:
                sha = r["sha256"]
                blur = self.blur and sha not in self.revealed
                with ui.element("div").classes("rb-card p-0 overflow-hidden"):
                    with ui.element("div").classes("rb-tile" + (" sel" if sha in self.selected else "")).on("click", lambda s=sha: self.toggle(s)):
                        raw(f'<img src="{api.thumb(sha)}" class="{"rb-blur" if blur else ""}" loading="lazy">')
                    with ui.column().classes("p-2 gap-0"):
                        name = (r.get("rel_path") or "").split("/")[-1]
                        ui.label(name).classes("text-xs font-medium truncate w-full").tooltip(r.get("rel_path") or "")
                        ui.label(f"{r.get('archive') or ''} · {r['score']:.2f}").classes("text-xs rb-muted")
                        raw("".join(f'<span class="rb-chip">{k} {v:.2f}</span>' if isinstance(v, (int, float)) else f'<span class="rb-chip">{k}</span>'
                                        for k, v in (r.get("signals") or {}).items()))
                        if r.get("payload", {}).get("snippet"):
                            ui.label(r["payload"]["snippet"][:140] + "…").classes("text-xs rb-muted")
                        with ui.row().classes("gap-1"):
                            ui.checkbox(value=sha in self.selected, on_change=lambda e, s=sha: (self.selected.add(s) if e.value else self.selected.discard(s), self.render()))
                            ui.button(icon="visibility", on_click=lambda s=sha: (self.revealed.symmetric_difference_update({s}), self.render())).props("flat dense round size=sm").tooltip("Reveal")
                            ui.button(icon="info", on_click=lambda s=sha: file_dialog(s, self.case_id, blur=self.blur and s not in self.revealed)).props("flat dense round size=sm").tooltip("Details")


async def file_dialog(sha: str, case_id: int | None = None, blur: bool = False, only_case: bool = False) -> None:
    """File details. only_case: don't name archives outside the case. blur: match the grid the dialog was opened from (click the picture to reveal it)."""
    f = await api.get(f"/files/{sha}", case_id=case_id, only_case=only_case)
    with page_dialog() as dlg, ui.card().classes("w-[900px] max-w-[95vw]"):
        with ui.row().classes("w-full no-wrap gap-4"):
            if f["media_kind"] in ("image", "video"):
                with ui.column().classes("w-1/2 gap-1"):
                    with ui.element("div").classes("w-full rounded overflow-hidden cursor-pointer" + (" rb-blur" if blur else "")) as media:
                        if f["media_kind"] == "image":
                            ui.image(api.full(sha)).classes("w-full")
                        else:
                            ui.video(api.full(sha)).classes("w-full")
                    hint = ui.label().classes("text-xs rb-muted")

                    def flip(media=media, hint=hint) -> None:
                        media.classes(toggle="rb-blur")
                        hint.text = "Blurred — click to reveal" if "rb-blur" in media.classes else "Click to blur again"

                    media.on("click", flip)
                    hint.text = "Blurred — click to reveal" if blur else "Click to blur"
            elif f["media_kind"] == "text":
                txt = await api.get(f"/files/{sha}/text")
                ui.label(txt[:3000]).classes("w-1/2 whitespace-pre-wrap text-sm bg-slate-50 p-2 rounded max-h-[60vh] overflow-auto")
            elif f["media_kind"] == "audio":
                ui.audio(api.full(sha)).classes("w-1/2")
            file_facts(f)
        ui.button("Close", on_click=dlg.close).props("flat")
    dlg.open()


def file_facts(f: dict) -> None:
    with ui.column().classes("grow gap-1 text-sm"):
        ui.label("COPIES").classes("text-xs font-bold rb-muted")
        for c in f["copies"]:
            where = c["device_path"] or c["rel_path"]
            extra = f" ({c['deleted_state']})" if c.get("deleted_state") and c["deleted_state"] != "Intact" else ""
            ui.label(f"{c['label']} › {where}{extra}").classes("break-all")
            facts = [f"Case {c['cases']}" if c.get("cases") else "", f"File date {str(c['mtime'])[:16].replace('T', ' ')}" if c.get("mtime") else ""]
            if any(facts):
                ui.label(" · ".join(x for x in facts if x)).classes("text-xs rb-muted -mt-1")
        if any(c.get("deleted_state") not in (None, "", "Intact") for c in f["copies"]):
            ui.label("Apps and phones also delete files automatically, so this doesn't prove someone did it on purpose.").classes("text-xs rb-muted")
        if m := f.get("metadata"):
            ui.label("SAVED BY THE CAMERA").classes("text-xs font-bold rb-muted mt-2")
            for k, v in (("Camera", m.get("camera")), ("Taken", m.get("taken")), ("Location", f"{m['lat']}, {m['lon']}" if "lat" in m else None)):
                if v:
                    ui.label(f"{k}: {v}")
            ui.label("Can be wrong if the camera's clock was wrong or someone edited it.").classes("text-xs rb-muted")
        if f.get("found_by"):
            ui.label("FOUND BY").classes("text-xs font-bold rb-muted mt-2")
            for fb in f["found_by"][:6]:
                chips = " ".join(f"[{k}]" for k in (fb["signals"] or {}))
                where = f" in the {fb['via'].lower()}" if fb.get("via") else ""  # a Search Text hit in a transcript, description, …
                ui.label(f"{fb['title'].split(' on ')[0]} {fb['score']:.2f} {chips}{where}")
                if fb.get("query"):
                    ui.label(f"for “{fb['query']}”").classes("text-xs rb-muted -mt-1")
        if f.get("derived_from"):
            ui.label("DERIVED FROM").classes("text-xs font-bold rb-muted mt-2")
            for d in f["derived_from"]:
                ui.label(f"{d['transform_key']} ({d['model']}) of {d['source_sha256'][:12]}… in {d['label']}")
        if f.get("derivatives"):
            ui.label("DERIVED OUTPUTS").classes("text-xs font-bold rb-muted mt-2")
            for d in f["derivatives"]:
                ui.label(f"{d['label']}")
        ui.label("HASHES").classes("text-xs font-bold rb-muted mt-2")
        ui.label(f"SHA-256 {f['sha256']}").classes("font-mono text-xs break-all")
        if f.get("md5"):
            ui.label(f"MD5 {f['md5']}").classes("font-mono text-xs")
        if f.get("pdq"):
            ui.label(f"PDQ {f['pdq']['hex'][:32]}… (quality {f['pdq']['quality']})").classes("font-mono text-xs")
        feats = f.get("features", {})
        if "faces" in feats:
            ui.label(f"Faces: {f['faces']}")
        if "essay" in feats and feats["essay"]["payload"]:
            ui.label("ESSAY HASH").classes("text-xs font-bold rb-muted mt-2")
            ui.label(feats["essay"]["payload"].get("essay", "")).classes("text-xs italic")
        if "deepfake" in feats and feats["deepfake"]["payload"]:
            p = feats["deepfake"]["payload"]
            ui.label(f"Deepfake: {p['prediction']} (real confidence {p['real_confidence']:.2f})")
        if "agegender" in feats and feats["agegender"]["payload"]:
            ui.label("Age & gender: " + ", ".join(f"{x['gender']} {x['age']}" for x in feats["agegender"]["payload"].get("faces", [])))
        if f.get("tags"):
            ui.label("TAGS").classes("text-xs font-bold rb-muted mt-2")
            raw("".join(f'<span class="rb-chip">{t["name"]}</span>' for t in f["tags"]))


# ---------------------------------------------------------------------------
# Type-to-confirm destructive dialog
# ---------------------------------------------------------------------------
def confirm_typed(title: str, lines: list[str], must_type: str, button: str, on_confirm: Callable[[], Any], note: str | None = None,
                  extra: Callable[[], Any] | None = None) -> None:
    with page_dialog() as dlg, ui.card().classes("w-[620px] max-w-[95vw]"):
        ui.label(title).classes("text-xl font-bold text-red-800")
        for ln in lines:
            ui.markdown(ln).classes("text-sm")
        if note:
            ui.label(note).classes("text-sm font-semibold text-green-800 bg-green-50 p-2 rounded")
        if extra:
            extra()
        inp = ui.input(f"Type {must_type} to confirm").props("outlined").classes("w-full")
        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=dlg.close).props("flat")
            btn = ui.button(button, color="red").props("disable")

            async def go():
                dlg.close()
                r = on_confirm()
                if hasattr(r, "__await__"):
                    await r

            btn.on_click(go)
            inp.on_value_change(lambda e: btn.props(remove="disable") if e.value == must_type else btn.props("disable"))
    dlg.open()

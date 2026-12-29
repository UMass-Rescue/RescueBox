"""Simulated-user smoke tests for the spike UI (needs the spike backend on :8010 with case123 imported)."""
import asyncio
import os
import uuid

import httpx
import pytest
from nicegui import ui
from nicegui.testing import User

API = os.environ.get("RB_WORKSPACE_API", "http://127.0.0.1:8010/api/workspace")  # the same backend the UI under test uses


async def open_case123(user: User) -> None:
    """Make case123 the open case, as a user would (other cases may exist and sort first)."""
    await user.open("/cases/1")
    await user.should_see("Open this case", retries=20)
    user.find("Open this case").click()
    await user.should_see("Case: case123", retries=20)


async def test_home_and_cases(user: User) -> None:
    await user.open("/workspace")
    await user.should_see("1. Cases")
    await user.should_see("6. Export")
    await user.open("/cases")
    await user.should_see("case123")


async def test_first_screen_offers_workflows_or_the_workspace(user: User) -> None:
    from frontend.workspace.guides_def import WORKFLOWS

    await user.open("/")
    await user.should_see("What do you need to do?", retries=20)
    for w in WORKFLOWS.values() if isinstance(WORKFLOWS, dict) else WORKFLOWS:
        await user.should_see(w.title)
    user.find("Open workspace").click()
    await user.should_see("1. Cases", retries=20)


async def test_guide_keeps_its_place(user: User) -> None:
    async with httpx.AsyncClient() as c:
        g = (await c.post(f"{API}/guides", json={"workflow": "device", "case_id": 1, "step": "add"})).json()
        try:
            await user.open(f"/guide/{g['id']}")
            await user.should_see("STEP 1 OF 6", retries=20)
            user.find("Next").click()  # nothing chosen yet, so it stays and says why
            await user.should_see("Choose the files first", retries=20)
            user.find("Skip for now").click()
            await user.should_see("STEP 2 OF 6", retries=20)
            assert (await c.get(f"{API}/guides/{g['id']}")).json()["step"] != g["step"]
            await user.open("/")
            await user.should_see("Pick up where you left off", retries=20)
        finally:
            await c.delete(f"{API}/guides/{g['id']}")


async def test_completed_task_can_be_reopened(user: User) -> None:
    async with httpx.AsyncClient() as c:
        g = (await c.post(f"{API}/guides", json={"workflow": "device", "case_id": 1, "step": "result"})).json()
        try:
            await c.patch(f"{API}/guides/{g['id']}", json={"finished": True})
            await user.open("/")
            await user.should_see("Completed tasks", retries=20)
            user.find("Completed tasks").click()
            await user.should_see("Open one to see its result", retries=20)
            await user.should_see(f"{g['case_number']}: Review a seized device")
            await user.open(f"/guide/{g['id']}?step=result")
            await user.should_see("You finished this", retries=20)
            await user.should_see("STEP 6 OF 6")
        finally:
            await c.delete(f"{API}/guides/{g['id']}")


async def test_changing_an_earlier_step_reopens_the_later_ones(user: User) -> None:
    async with httpx.AsyncClient() as c:
        g = (await c.post(f"{API}/guides", json={"workflow": "victim", "case_id": 1, "step": "query"})).json()
        try:
            async def patch(**body) -> dict:
                return (await c.patch(f"{API}/guides/{g['id']}", json=body)).json()

            pic = {"sha256": "a" * 64, "name": "first.jpg", "md5": "", "sha1": "", "in_rescuebox": False, "path": "/none", "preview": "data:,"}
            await patch(state={"query": pic}, done={k: "2026-12-23T10:00:00" for k in ("query", "series", "faces")})
            await user.open(f"/guide/{g['id']}?step=query")
            await user.should_see("Your picture", retries=20)
            await user.should_not_see("Go through steps")  # looking back changes nothing
            await patch(state={"query": {**pic, "sha256": "b" * 64, "name": "second.jpg"}})
            await user.open(f"/guide/{g['id']}?step=query")
            await user.should_see("You chose another picture. Go through steps 2 and 3 again", retries=20)
            await user.open(f"/guide/{g['id']}?step=faces")  # looking ahead is fine, and leads back
            await user.should_see("Continue from step 2", retries=20)
            await user.should_see("Undo choosing “second.jpg”")
            await patch(state={"query": {**pic, "sha256": "c" * 64, "name": "third.jpg"}})
            await user.open(f"/guide/{g['id']}?step=query")
            await user.should_see("Undo choosing “third.jpg”", retries=20)  # only the latest change, and it says which one
            user.find("Undo choosing “third.jpg”").click()
            await user.should_see("Undo choosing “second.jpg”", retries=20)
            user.find("Undo choosing “second.jpg”").click()
            await user.should_not_see("Go through steps", retries=20)  # nothing to go through again
            now = (await c.get(f"{API}/guides/{g['id']}")).json()
            assert now["state"]["query"] == pic and not now["drift"] and now["undo"] is None
        finally:
            await c.delete(f"{API}/guides/{g['id']}")


async def test_canceled_import_can_be_finished(user: User, tmp_path) -> None:
    for i in range(400):
        (tmp_path / f"{i}.txt").write_text(f"note {i} {tmp_path}")
    async with httpx.AsyncClient() as c:
        async def archive(aid: int) -> dict:
            return next(a for a in (await c.get(f"{API}/archives")).json() if a["id"] == aid)

        async def ended(jid: int) -> str:
            for _ in range(200):
                if (s := (await c.get(f"{API}/jobs/{jid}")).json()["status"]) not in ("queued", "running"):
                    return s
                await asyncio.sleep(0.1)
            return "still running"

        case = (await c.post(f"{API}/cases", json={"case_number": f"UI test import {uuid.uuid4().hex[:8]}"})).json()
        r = (await c.post(f"{API}/imports", json={"kind": "folder", "path": str(tmp_path), "label": f"unfinished {uuid.uuid4().hex[:8]}", "case_id": case["id"]})).json()
        g = (await c.post(f"{API}/guides", json={"workflow": "tip", "case_id": case["id"], "step": "known"})).json()
        try:
            await c.post(f"{API}/jobs/{r['job_id']}/cancel")
            assert await ended(r["job_id"]) == "canceled"
            assert (await archive(r["archive_id"]))["status"] == "failed"
            await c.patch(f"{API}/guides/{g['id']}", json={"state": {  # not added in this workflow
                "evidence": [r["archive_id"]], "authorized": {"by": "me", "at": "2026-12-23T10:00:00", "archives": [r["archive_id"]]}}})
            await user.open(f"/guide/{g['id']}?step=known")
            await user.should_see("wasn't fully added", retries=20)
            await user.should_not_see("still processing files")
            user.find("Finish adding").click()
            await user.should_not_see("wasn't fully added", retries=100)
            await user.should_not_see("still processing files", retries=100)
            a = await archive(r["archive_id"])
            assert (a["status"], a["n_files"], a["import_job"]) == ("ready", 400, None)
            assert (await c.post(f"{API}/archives/{r['archive_id']}/resume")).status_code == 409
        finally:
            await c.delete(f"{API}/guides/{g['id']}")
            await c.delete(f"{API}/archives/{r['archive_id']}", params={"confirm_label": r["label"]})
            await c.delete(f"{API}/cases/{case['id']}")


async def test_every_workflow_offers_a_new_case_first(user: User) -> None:
    from frontend.workspace.guides_def import WORKFLOWS

    for key, w in WORKFLOWS.items():
        await user.open(f"/guides/new/{key}")
        await user.should_see("Your name", retries=20)  # only shown for a new case
        await user.should_see(w.case_label)


async def test_case_can_be_changed_in_step_1(user: User) -> None:
    async with httpx.AsyncClient() as c:
        new = (await c.post(f"{API}/cases", json={"case_number": "UI test other case"})).json()
        g = (await c.post(f"{API}/guides", json={"workflow": "device", "case_id": 1, "step": "add"})).json()
        try:
            await user.open(f"/guide/{g['id']}")
            await user.should_see("Change case", retries=20)
            user.find("Change case").click()
            await user.should_see("Correct the number", retries=20)
            r = await c.post(f"{API}/guides/{g['id']}/case", json={"case_id": new["id"], "step": "add"})
            assert r.json()["case_id"] == new["id"] and r.json()["state"]["evidence"] == []
            await user.open(f"/guide/{g['id']}")
            await user.should_see("Case UI test other case", retries=20)
        finally:
            await c.delete(f"{API}/guides/{g['id']}")
            await c.delete(f"{API}/cases/{new['id']}")


async def test_finding_a_series_starts_with_a_picture(user: User) -> None:
    async with httpx.AsyncClient() as c:
        g = (await c.post(f"{API}/guides", json={"workflow": "victim", "case_id": 1, "step": "query"})).json()
        try:
            await user.open(f"/guide/{g['id']}")
            await user.should_see("Choose a picture from this computer", retries=20)
            user.find("Next").click()
            await user.should_see("Choose a picture first", retries=20)
            await user.open(f"/guide/{g['id']}?step=series")
            await user.should_see("Choose a picture in step 1 first", retries=20)
        finally:
            await c.delete(f"{API}/guides/{g['id']}")


async def test_one_tick_confirms_authority(user: User) -> None:
    async with httpx.AsyncClient() as c:
        g = (await c.post(f"{API}/guides", json={"workflow": "tip", "case_id": 1, "step": "authorize"})).json()
        try:
            await user.open(f"/guide/{g['id']}?step=known")  # locked, so it opens the confirmation instead
            await user.should_see("I'm authorized to view the files", retries=20)
            user.find("Next").click()
            await user.should_see("Tick the box to go on", retries=20)
            user.find(kind=ui.checkbox).click()
            user.find("Next").click()
            await user.should_see("STEP 3 OF 5", retries=20)
        finally:
            await c.delete(f"{API}/guides/{g['id']}")


async def test_case_page_lists_archives(user: User) -> None:
    await user.open("/cases/1")
    await user.should_see("laptop-photos")
    await user.should_see("Pixel 7 seized phone")


async def test_import_preview(user: User) -> None:
    await user.open("/import")
    await user.should_see("Pre-processing")
    await user.should_see("Semantic hash")


async def test_find_face_shows_preparation_dialog(user: User) -> None:
    await open_case123(user)
    await user.open("/investigate/find_face")
    await user.should_see("data archive(s)", retries=20)  # the scope picker has loaded
    # the page may restore the latest Find Face run (with its scope); run on case123 explicitly
    next(e for e in user.find(kind=ui.select).elements if e.props.get("label") == "Case").value = 1
    await user.should_see("case case123", retries=20)
    user.find(kind=ui.input, content="Photo of the person").type(
        __import__("os").path.expanduser("~/.rescuebox/spike/queries/query_merkel.jpg"))
    user.find("Run").click()
    await user.should_see("Some preparation will run first", retries=30)
    await user.should_see("PREPARING PIXEL 7 SEIZED PHONE")


async def test_review_session_verdict(user: User) -> None:
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{API}/review/sessions", json={"scope": {"kind": "case", "id": 1}, "filters": [{"key": "unreviewed"}], "stack": True})
        sid = r.json()["session_id"]
        reviewed = lambda: c.get(f"{API}/review/sessions/{sid}", params={"status": "reviewed"})  # noqa: E731
        before = {it["sha"] for it in (await reviewed()).json()["items"]}
    await user.open(f"/review/session/{sid}")
    await user.should_see("VERDICT", retries=20)
    total = (await asyncio.to_thread(lambda: httpx.get(f"{API}/review/sessions/{sid}"))).json()["counts"]["all"]
    await user.should_see(f"{len(before)} of {total} reviewed", retries=20)  # not "Page 1 of 1"
    user.find("1 Relevant").click()
    await user.should_see(f"{len(before) + 1} of {total} reviewed", retries=30)
    async with httpx.AsyncClient() as c:  # remove only the verdict this test added
        after = (await c.get(f"{API}/review/sessions/{sid}", params={"status": "reviewed"})).json()["items"]
        new = [it["sha"] for it in after if it["sha"] not in before]
        assert len(new) == 1
        await c.delete(f"{API}/verdicts", params={"case_id": 1, "sha256": new[0]})


async def test_results_grid_tagging(user: User) -> None:
    await user.open("/results/3")
    await user.should_see("result(s)", retries=20)
    user.find("Select all").click()
    user.find("Tag selected").click()
    await user.should_see("Tags belong to files, not to a job", retries=10)
    user.find(kind=ui.input, content="…or a new tag").type("UI test tag")
    user.find(kind=ui.button, content="Tag").click()  # the dialog's button, not the "Run on" toggle's Tag option
    await user.should_see("tagged 'UI test tag'", retries=20)
    async with httpx.AsyncClient() as c:
        tags = (await c.get(f"{API}/tags")).json()
        t = next(t for t in tags if t["name"] == "UI test tag")
        assert t["n_files"] > 0
        await c.delete(f"{API}/tags/{t['id']}")


async def test_transform_page_shows_plan(user: User) -> None:
    await open_case123(user)
    await user.open("/transform/describe_images")
    await user.should_see("Descriptions (moondream)", retries=30)


async def test_export_vics_from_ui(user: User) -> None:
    await open_case123(user)
    await user.open("/export/vics")
    await user.should_see("case case123", retries=20)
    user.find("Export").click()
    await user.should_see("Submitted: Export", retries=20)  # fire-and-forget: notice + View job, form stays
    await user.should_see("View job")
    async with httpx.AsyncClient() as c:
        for _ in range(60):
            j = (await c.get(f"{API}/jobs", params={"limit": 1, "type": "export"})).json()[0]
            if j["status"] not in ("queued", "running"):
                break
            await asyncio.sleep(1)
    assert j["status"] == "succeeded" and j["result_summary"]["path"].endswith(".json")


async def test_job_page_shows_outcome_and_actions(user: User) -> None:
    async with httpx.AsyncClient() as c:
        j = (await c.get(f"{API}/jobs", params={"limit": 1, "type": "export"})).json()[0]
    await user.open(f"/jobs/{j['id']}")
    await user.should_see("Export complete", retries=20)
    await user.should_see("Open folder")


async def test_archive_review_is_browse_only(user: User) -> None:
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{API}/review/sessions", json={"scope": {"kind": "archive", "id": 2}, "filters": [], "stack": True})
        assert (await c.put(f"{API}/verdicts", json={"sha256": "x", "category": 1})).status_code == 422
    await user.open(f"/review/session/{r.json()['session_id']}")
    await user.should_see("browse + tag only", retries=20)
    await user.should_not_see("VERDICT")


async def test_archives_page_lists_every_archive(user: User) -> None:
    archives = (await asyncio.to_thread(lambda: httpx.get(f"{API}/archives"))).json()
    tops = [a for a in archives if a["parent_archive_id"] is None]
    await user.open("/archives")
    await user.should_see("not in any case", retries=20)  # the summary line
    for a in tops:
        await user.should_see(a["label"])
    for t in tops:  # transformations start folded under their archive
        below = [a for a in archives if a["parent_archive_id"] == t["id"]]
        if below:
            await user.should_not_see(below[0]["label"])
            user.find(marker=f"transformations-{t['id']}").click()
            await user.should_see(below[0]["label"], retries=20)
            break
    in_case = [a for a in tops if a["case_refs"]]
    if in_case:
        await user.should_see(in_case[0]["case_refs"][0]["case_number"])  # its case, as a link
        user.find(kind=ui.switch, content="Not in any case").click()
        await user.should_not_see(in_case[0]["label"], retries=20)


async def test_review_browse_opens_an_archive_directly(user: User) -> None:
    archives = (await asyncio.to_thread(lambda: httpx.get(f"{API}/archives"))).json()
    original = next(a for a in archives if a["kind"] != "derived")
    described = next((a for a in archives if a["transform_key"] == "describe_images"), None)
    async with httpx.AsyncClient() as c:
        r = (await c.post(f"{API}/archives/{original['id']}/review", json={"mode": "image"})).json()
        assert r["mode"] == "image" and not r["vias"]
        if described:  # a transformation is read as text, starting on its kind of text
            d = (await c.post(f"{API}/archives/{described['id']}/review", json={"mode": "image"})).json()
            assert d["mode"] == "text" and d["vias"] == ["Description"]
    await user.open(f"/review/session/{r['session_id']}")
    await user.should_see("browse + tag only", retries=20)


async def test_import_browse_opens_folder_picker(user: User) -> None:
    await user.open("/import")
    await user.should_see("Pre-processing")
    user.find("Browse").click()
    await user.should_see("Select this folder", retries=20)


async def test_browse_remembers_last_folder(user: User) -> None:
    from frontend.workspace.components import _remember_browse_dir

    await user.open("/import")
    await user.should_see("Browse", retries=20)
    _remember_browse_dir(__import__("os").path.expanduser("~/.rescuebox/spike"))
    user.find("Browse").click()
    await user.should_see("thumbs", retries=20)  # a subfolder of the remembered folder


async def test_text_review_reads_evidence_through_its_texts(user: User) -> None:
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{API}/review/sessions", json={"scope": {"kind": "case", "id": 1}, "filters": [], "stack": True, "mode": "text"})
        sid = r.json()["session_id"]
        items = (await c.get(f"{API}/review/sessions/{sid}")).json()["items"]
    assert items and all(it["texts"] for it in items)
    # generated files (descriptions, transcripts) are folded into the evidence they were made from
    assert not any(it["name"].endswith((".jpg.txt", ".ogg.txt")) for it in items)
    assert any(t["via"] == "Description" for it in items for t in it["texts"])
    await user.open(f"/review/session/{sid}")
    await user.should_see("TEXT FROM", retries=20)
    await user.should_see("Find in text", retries=20)
    await user.should_see("VERDICT")


async def test_review_after_transform_reads_the_new_text(user: User) -> None:
    async with httpx.AsyncClient() as c:
        runs = [j for j in (await c.get(f"{API}/jobs", params={"limit": 100})).json()
                if j["type"] == "transform" and j["status"] == "succeeded" and (j.get("result_summary") or {}).get("made")]
        if not runs:
            pytest.skip("no Transform run with output in the spike data")
        r = (await c.post(f"{API}/jobs/{runs[0]['id']}/review", json={"case_id": 1})).json()
    assert r["vias"], "the review should open on the kind of text the run made"
    await user.open(f"/review/session/{r['session_id']}?vias={r['vias'][0]}")
    await user.should_see("TEXT FROM", retries=20)
    await user.should_see(r["vias"][0], retries=20)


async def test_break_reminder_opens_once_and_can_be_turned_off(user: User, monkeypatch) -> None:
    from types import SimpleNamespace

    from frontend.workspace import shell

    clock = [1_800_000_000.0]

    def fast() -> float:
        clock[0] += 20  # every check is 20 seconds later, so a minute passes every few checks
        return clock[0]

    def reminders() -> list:
        return [d for d in user.client.layout.descendants() if isinstance(d, ui.dialog) and d.value
                and any(getattr(e, "text", "") == "Time for a break?" for e in d.descendants())]

    monkeypatch.setattr(shell, "time", SimpleNamespace(time=fast))
    monkeypatch.setattr(shell, "BREAK_CHECK_S", 0.05)
    async with httpx.AsyncClient() as c:
        before = next(s for s in (await c.get(f"{API}/settings")).json() if s["key"] == "break_minutes")
        g = (await c.post(f"{API}/guides", json={"workflow": "device", "case_id": 1, "step": "add"})).json()
        try:
            await c.put(f"{API}/settings/break_minutes", json={"value": 1})
            await user.open(f"/guide/{g['id']}")
            await user.should_see("Time for a break?", retries=30)
            await asyncio.sleep(2)  # many more minutes pass
            assert len(reminders()) == 1
            user.find("Keep going").click()
            await asyncio.sleep(0.02)
            await user.should_see("Time for a break?", retries=30)  # comes back after the next stretch
            await asyncio.sleep(1)
            assert len(reminders()) == 1
            reminders()[0].close()  # as with Esc, or a click beside it
            await asyncio.sleep(1)
            assert len(reminders()) == 1
            box = [e for e in reminders()[0].descendants() if isinstance(e, ui.checkbox)][0]
            assert box.text == "Don't remind me again"
            box.set_value(True)
            reminders()[0].close()
            await user.should_see("Break reminders are off", retries=20)
            await asyncio.sleep(2)
            assert not reminders()
            saved = next(s for s in (await c.get(f"{API}/settings")).json() if s["key"] == "break_minutes")
            assert saved["value"] == 0
        finally:
            await c.delete(f"{API}/guides/{g['id']}")
            if before["is_default"]:
                await c.delete(f"{API}/settings/break_minutes")
            else:
                await c.put(f"{API}/settings/break_minutes", json={"value": before["value"]})

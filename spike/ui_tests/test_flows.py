"""Simulated-user smoke tests for the spike UI (needs the spike backend on :8010 with case123 imported)."""
import asyncio
import os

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
    await user.open("/")
    await user.should_see("1. Cases")
    await user.should_see("6. Export")
    await user.open("/cases")
    await user.should_see("case123")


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

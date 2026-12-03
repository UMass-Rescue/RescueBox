"""Simulated-user smoke tests for the spike UI (needs the spike backend on :8010 with case123 imported)."""
import asyncio

import httpx
from nicegui import ui
from nicegui.testing import User

API = "http://127.0.0.1:8010/api/workspace"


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
    await user.open("/investigate/find_face")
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
    await user.open(f"/review/session/{sid}")
    await user.should_see("of 20 reviewed", retries=20)
    await user.should_see("VERDICT", retries=20)
    user.find("1 Relevant").click()
    await user.should_see("1 of 20 reviewed", retries=30)
    async with httpx.AsyncClient() as c:  # clean up so the demo starts unreviewed
        sess = (await c.get(f"{API}/review/sessions/{sid}", params={"status": "reviewed"})).json()
        for it in sess["items"]:
            await c.delete(f"{API}/verdicts", params={"case_id": 1, "sha256": it["sha"]})

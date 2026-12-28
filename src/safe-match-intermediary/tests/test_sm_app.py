import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from rb.lib.safe_match import (
    NOT_RUNNING,
    STUB,
    WARNINGS,
    SafeMatchClient,
    status_warning,
)
from safe_match_intermediary.app import TOKEN_FILE, TOKEN_HEADER, create_app
from safe_match_intermediary.config import Settings
from safe_match_intermediary.stub import FakeApi
from safe_match_intermediary.unlock import send

Unlock = Callable[[httpx.Client], None]
SECRET = "sentinel-value-never-echoed"
UPLOAD = {
    "sha256": "a" * 64,
    "investigator_email": "x@example.org",
    "essay_version": 1,
    "essay": "A red bicycle leans against a brick wall beside a wooden door.",
}
UNRELATED = {
    **UPLOAD,
    "sha256": "b" * 64,
    "essay": "A bowl of oranges sits on a kitchen table under a window.",
}
PARAPHRASE = "A red bike rests against a brick wall next to a door."


def serve(
    settings: Settings, transport: httpx.MockTransport | None = None
) -> TestClient:
    return TestClient(create_app(settings, transport), base_url="http://127.0.0.1")


def wait_until(condition: Callable[[], bool], seconds: float = 2.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


def on_query(
    response: Callable[[httpx.Request], httpx.Response],
) -> httpx.MockTransport:
    api = FakeApi()

    def handler(request: httpx.Request) -> httpx.Response:
        return response(request) if request.url.path == "/v1/query" else api(request)

    return httpx.MockTransport(handler)


def test_bodies_must_be_declared_json(stub_settings: Settings) -> None:
    with serve(stub_settings) as client:
        for headers in ({}, {"content-type": "text/plain"}):
            response = client.post(
                "/v1/upload", content=json.dumps(UPLOAD), headers=headers
            )
            assert response.status_code == 415
        assert client.get("/v1/status").json()["outbox"] == {"pending": 0, "failed": 0}


def test_other_hosts_and_large_bodies_are_refused(stub_settings: Settings) -> None:
    with serve(stub_settings) as client:
        assert (
            client.get("/v1/status", headers={"host": "evil.example"}).status_code
            == 400
        )
        large = {**UPLOAD, "essay": "x" * 70_000}
        assert client.post("/v1/upload", json=large).status_code == 413


def test_invalid_fields_are_named_not_echoed(stub_settings: Settings) -> None:
    with serve(stub_settings) as client:
        response = client.post("/v1/upload", json={**UPLOAD, "essay_version": SECRET})
    assert response.status_code == 400
    assert response.json()["error"]["details"] == {"fields": ["essay_version"]}
    assert SECRET not in response.text


@pytest.mark.parametrize("field", ["essay", "file_name", "\ud800"])
def test_invalid_unicode_is_refused(stub_settings: Settings, field: str) -> None:
    body = json.dumps({**UPLOAD, field: "a \ud800 b"})
    headers = {"content-type": "application/json"}
    with serve(stub_settings) as client:
        response = client.post("/v1/upload", content=body, headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (
        400,
        "invalid_json",
    )


def test_uploads_wait_until_unlocked(live_settings: Settings, unlock: Unlock) -> None:
    api = FakeApi()
    with serve(live_settings, httpx.MockTransport(api)) as client:
        assert client.post("/v1/upload", json=UPLOAD).status_code == 202
        query = client.post("/v1/query", json={"essay": PARAPHRASE})
        status = client.get("/v1/status").json()
        assert (query.status_code, query.json()["error"]["code"]) == (503, "locked")
        assert (status["remote"], status["outbox"]["pending"]) == ("locked", 1)
        assert not api.essays
        unlock(client)
        wait_until(lambda: client.get("/v1/status").json()["outbox"]["pending"] == 0)
        assert UPLOAD["sha256"] in api.essays


def test_a_restart_locks_again_and_keeps_the_queue(
    live_settings: Settings, unlock: Unlock
) -> None:
    down = httpx.MockTransport(lambda request: httpx.Response(503))
    with serve(live_settings, down) as client:
        unlock(client)
        client.post("/v1/upload", json=UPLOAD)
    with serve(live_settings, down) as client:
        status = client.get("/v1/status").json()
    assert (status["remote"], status["outbox"]["pending"]) == ("locked", 1)


def test_credentials_are_never_written(
    live_settings: Settings, credentials: dict, tmp_path: Path, unlock: Unlock
) -> None:
    with serve(live_settings, httpx.MockTransport(FakeApi())) as client:
        unlock(client)
        client.post("/v1/upload", json=UPLOAD)
        files = [path for path in tmp_path.rglob("*") if path.is_file()]
        stored = b"".join(path.read_bytes() for path in files)
    assert {"outbox.db", TOKEN_FILE} <= {path.name for path in files}
    for field in ("client_id", "client_secret"):
        assert credentials[field].encode() not in stored


def test_unlocking_needs_this_runs_token(
    live_settings: Settings, credentials: dict, tmp_path: Path
) -> None:
    with serve(live_settings):
        old = (tmp_path / TOKEN_FILE).read_text()
    with serve(live_settings) as client:
        if os.name == "posix":
            assert (tmp_path / TOKEN_FILE).stat().st_mode & 0o777 == 0o600
        for headers in ({}, {TOKEN_HEADER: ""}, {TOKEN_HEADER: old}):
            response = client.post("/v1/unlock", json=credentials, headers=headers)
            assert response.status_code == 403
        assert client.get("/v1/status").json()["remote"] == "locked"


def test_invalid_credentials_leave_it_locked(
    live_settings: Settings, credentials: dict, tmp_path: Path
) -> None:
    changed = {**credentials, "api_url": f"http://{SECRET}"}
    with serve(live_settings) as client:
        headers = {TOKEN_HEADER: (tmp_path / TOKEN_FILE).read_text()}
        response = client.post("/v1/unlock", json=changed, headers=headers)
        assert client.get("/v1/status").json()["remote"] == "locked"
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert SECRET not in response.text


def test_new_credentials_replace_the_old(
    live_settings: Settings, credentials: dict, tmp_path: Path
) -> None:
    api = FakeApi()

    def only_new(request: httpx.Request) -> httpx.Response:
        if (
            request.url.host != "new.test.example"
            and request.url.path != "/oauth2/token"
        ):
            return httpx.Response(401)
        return api(request)

    def state() -> str:
        return client.get("/v1/status").json()["remote"]

    with serve(live_settings, httpx.MockTransport(only_new)) as client:
        send(client, tmp_path, credentials)
        wait_until(lambda: state() == "unauthorized")
        client.post("/v1/upload", json=UPLOAD)
        send(client, tmp_path, {**credentials, "api_url": "https://new.test.example"})
        wait_until(lambda: UPLOAD["sha256"] in api.essays)
        assert state() == "ok"


def test_stub_mode_takes_no_credentials(
    stub_settings: Settings, credentials: dict
) -> None:
    with serve(stub_settings) as client:
        assert client.post("/v1/unlock", json=credentials).status_code == 409


def test_query_responses_carry_only_known_fields(
    live_settings: Settings, unlock: Unlock
) -> None:
    api = FakeApi()
    api.upload(UPLOAD)

    def leaky(request: httpx.Request) -> httpx.Response:
        payload = api.query(json.loads(request.content))
        payload["matches"][0]["essay"] = SECRET
        payload["matches"][0]["investigators"][0]["client_id"] = SECRET
        return httpx.Response(200, json=payload)

    with serve(live_settings, on_query(leaky)) as client:
        unlock(client)
        response = client.post("/v1/query", json={"essay": PARAPHRASE})
    assert response.json()["matches"][0]["sha256"] == UPLOAD["sha256"]
    assert SECRET not in response.text


@pytest.mark.parametrize(
    "remote,body,status,code",
    [
        (
            400,
            {"error": {"code": "invalid_request", "message": "m"}},
            400,
            "invalid_request",
        ),
        (401, {"message": "Unauthorized"}, 503, "remote_unauthorized"),
        (403, {"message": "Forbidden"}, 503, "remote_forbidden"),
        (500, {"message": "Internal"}, 503, "remote_unavailable"),
    ],
)
def test_remote_errors_map_to_local_errors(
    live_settings: Settings,
    unlock: Unlock,
    remote: int,
    body: dict,
    status: int,
    code: str,
) -> None:
    reply = on_query(lambda request: httpx.Response(remote, json=body))
    with serve(live_settings, reply) as client:
        unlock(client)
        response = client.post("/v1/query", json={"essay": PARAPHRASE})
        state = client.get("/v1/status").json()["remote"]
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert state == {400: "ok"}.get(status, code.removeprefix("remote_"))


def test_sensitive_values_never_reach_the_logs(
    live_settings: Settings,
    credentials: dict,
    unlock: Unlock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise RuntimeError(json.loads(request.content)["essay"])

    caplog.set_level(logging.DEBUG)
    secret_upload = {**UPLOAD, "investigator_email": f"{SECRET}@example.org"}
    with serve(live_settings, on_query(broken)) as client:
        unlock(client)
        assert client.post(
            "/v1/upload", json={**secret_upload, "essay": SECRET}
        ).is_success
        wait_until(lambda: client.get("/v1/status").json()["outbox"]["pending"] == 0)
        response = client.post("/v1/query", json={"essay": SECRET})
    assert (response.status_code, response.json()["error"]["code"]) == (
        500,
        "internal_error",
    )
    assert "RuntimeError" in caplog.text
    for value in (SECRET, credentials["client_secret"], "stub-token"):
        assert value not in caplog.text


def test_stub_mode_keeps_no_files(stub_settings: Settings, tmp_path: Path) -> None:
    with serve(stub_settings) as client:
        SafeMatchClient(http=client).upload(**UPLOAD)
    assert list(tmp_path.iterdir()) == []


def test_sdk_round_trip_in_stub_mode(stub_settings: Settings) -> None:
    with serve(stub_settings) as client:
        sdk = SafeMatchClient(http=client)
        sdk.upload(**UPLOAD, file_name="IMG_0001.jpg")
        sdk.upload(**UNRELATED)
        wait_until(lambda: sdk.status()["outbox"]["pending"] == 0)
        best = sdk.query(PARAPHRASE, top_k=2)["matches"][0]
    assert best["sha256"] == UPLOAD["sha256"]
    assert best["investigators"][0]["file_name"] == "IMG_0001.jpg"


def test_sdk_warnings_match_the_server_states(
    stub_settings: Settings, live_settings: Settings
) -> None:
    with serve(stub_settings) as client:
        assert status_warning(SafeMatchClient(http=client).status()) == STUB
    with serve(live_settings) as client:
        status = SafeMatchClient(http=client).status()
    assert status_warning(status) == WARNINGS["locked"]
    assert status_warning(
        SafeMatchClient("http://127.0.0.1:9", timeout=2).status()
    ) == (NOT_RUNNING)

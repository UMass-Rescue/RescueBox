import io
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

import smoketest
from safe_match_intermediary import unlock
from safe_match_intermediary.config import CredentialsError

READ = """
from safe_match_intermediary.unlock import read_credentials
print("READ", read_credentials()["client_id"])
print("NEXT", input())
"""


def status(remote: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(200, json={"remote": remote})


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handler)
    )


def test_piped_credentials_are_read(
    credentials: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(credentials)))
    assert unlock.read_credentials() == credentials


@pytest.mark.parametrize(
    "text", ["", "test-secret", '{"client_secret": "test-secret"}']
)
def test_unusable_input_is_refused_without_repeating_it(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    with pytest.raises(CredentialsError) as raised:
        unlock.read_credentials()
    assert "test-secret" not in str(raised.value)


@pytest.mark.skipif(os.name != "posix", reason="needs a pseudo-terminal")
@pytest.mark.parametrize("indent", [None, 2])
def test_a_paste_is_read_whole_and_never_shown(
    credentials: dict, indent: int | None
) -> None:
    import pty

    ours, theirs = pty.openpty()
    env = {**os.environ, "PYTHONPATH": smoketest.python_path()}
    process = subprocess.Popen(
        [sys.executable, "-c", READ],
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        env=env,
    )
    os.close(theirs)
    shown = ""

    def until(text: str) -> None:
        nonlocal shown
        while text not in shown:
            shown += os.read(ours, 4096).decode()

    try:
        until("not show):")
        time.sleep(0.5)  # the prompt comes just before the echo is turned off
        os.write(ours, (json.dumps(credentials, indent=indent) + "\n").encode())
        until("READ test-client")
        os.write(ours, b"visible again\n")
        until("NEXT visible again")
        assert process.wait(10) == 0
    finally:
        process.kill()
        process.wait()
        os.close(ours)
    assert credentials["client_secret"] not in shown
    assert shown.count("visible again") == 2  # echoed, then printed


def test_a_service_that_is_not_running_is_reported(
    tmp_path: Path, credentials: dict
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("test-secret")

    with pytest.raises(unlock.UnlockError, match="Cannot read"):
        unlock.send(client(refuse), tmp_path, credentials)
    (tmp_path / unlock.TOKEN_FILE).write_text("token")
    with pytest.raises(unlock.UnlockError, match="not running"):
        unlock.send(client(refuse), tmp_path, credentials)


@pytest.mark.parametrize(
    "remote,code,text",
    [
        ("ok", 0, "unlocked"),
        ("unauthorized", 1, "rejected"),
        ("unavailable", 0, "could not check"),
    ],
)
def test_the_outcome_is_reported(
    remote: str,
    code: int,
    text: str,
    credentials: dict,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    (tmp_path / unlock.TOKEN_FILE).write_text("token")
    monkeypatch.setenv("RESCUEBOX_SAFE_MATCH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(unlock, "read_credentials", lambda: credentials)
    fake = client(status(remote))
    monkeypatch.setattr(httpx, "Client", lambda **options: fake)
    assert unlock.main() == code
    output = capsys.readouterr()
    assert text in output.out and "test-secret" not in output.out + output.err

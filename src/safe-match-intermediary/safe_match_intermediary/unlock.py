"""Give a running intermediary its UMass credentials: they are kept only in its memory.

Run as python -m safe_match_intermediary.unlock after each start of the service. It
asks for the credentials JSON without showing it, or reads it from a pipe.
"""

import getpass
import json
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx

from .app import TOKEN_FILE, TOKEN_HEADER
from .config import CredentialsError, Settings, parse_credentials

PROMPT = "Paste the credentials JSON from UMass, then press Enter (it will not show):"
CHECK_SECONDS = 90.0
OUTCOMES = {
    "ok": "Safe Match is unlocked: UMass accepted the credentials.",
    "unauthorized": "UMass rejected the credentials. Run this again with the right "
    "ones; new ones work only after UMass redeploys its service.",
    "forbidden": "The credentials lack a needed permission; ask UMass to reissue them.",
}
UNCONFIRMED = (
    "Safe Match has the credentials, but could not check them with UMass yet. "
    "It keeps trying; see /v1/status."
)


class UnlockError(Exception):
    """A failure to unlock, described without credentials."""


def read_credentials() -> dict:
    """The credentials JSON, pasted without echo or piped in."""
    if sys.stdin.isatty():
        print(PROMPT, file=sys.stderr, flush=True)
        with closing(_hidden_lines()) as lines:
            text = _until_closing_brace(lines)
    else:
        text = sys.stdin.read()
    try:
        data = json.loads(text)
    except ValueError:
        raise CredentialsError("The credentials are not valid JSON.") from None
    parse_credentials(data)
    return data


def _until_closing_brace(lines: Iterator[str]) -> str:
    """One pasted object, which holds no nested ones."""
    text = ""
    for line in lines:
        text += line + "\n"
        if line.rstrip().endswith("}"):
            break
    return text


def _hidden_lines() -> Iterator[str]:
    """Lines typed without echo. getpass alone would drop all but a paste's first."""
    try:
        import termios
    except ImportError:  # Windows, where getpass reads key by key and drops nothing
        while True:
            yield getpass.getpass("")
    terminal = sys.stdin.fileno()
    before = termios.tcgetattr(terminal)
    hidden = [*before]
    hidden[3] &= ~termios.ECHO
    try:
        termios.tcsetattr(terminal, termios.TCSADRAIN, hidden)
        for line in sys.stdin:
            yield line.rstrip("\n")
    finally:
        # Also discards the rest of a paste, which would otherwise reach the shell
        termios.tcsetattr(terminal, termios.TCSAFLUSH, before)


def send(http: httpx.Client, data_dir: Path, credentials: dict) -> None:
    try:
        token = (data_dir / TOKEN_FILE).read_text()
    except OSError:
        raise UnlockError(
            f"Cannot read {data_dir / TOKEN_FILE}. Run this as the user that runs the "
            "intermediary, with the same settings, while it runs in live mode."
        ) from None
    headers = {TOKEN_HEADER: token}
    try:
        response = http.post("/v1/unlock", json=credentials, headers=headers)
    except httpx.HTTPError:
        raise UnlockError("The Safe Match intermediary is not running.") from None
    if not response.is_success:
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = f"The intermediary answered HTTP {response.status_code}."
        raise UnlockError(message)


def outcome(http: httpx.Client, seconds: float = CHECK_SECONDS) -> str:
    """The connection's state once UMass has answered, or the last one seen."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            state = http.get("/v1/status").json()["remote"]
        except (httpx.HTTPError, ValueError, KeyError):
            raise UnlockError("The Safe Match intermediary stopped.") from None
        if state != "unchecked" or time.monotonic() > deadline:
            return state
        time.sleep(0.5)


def main() -> int:
    settings = Settings.from_env()
    url = f"http://127.0.0.1:{settings.port}"
    try:
        credentials = read_credentials()
        # No proxy settings: a proxy would see the credentials
        with httpx.Client(base_url=url, timeout=10, trust_env=False) as http:
            send(http, settings.data_dir, credentials)
            print("Checking the credentials with UMass...", flush=True)
            state = outcome(http)
    except (CredentialsError, UnlockError) as error:
        print(f"Not unlocked: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    print(OUTCOMES.get(state, UNCONFIRMED))
    return 1 if state in ("unauthorized", "forbidden") else 0


if __name__ == "__main__":
    raise SystemExit(main())

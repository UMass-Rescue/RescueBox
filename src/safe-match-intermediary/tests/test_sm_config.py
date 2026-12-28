from pathlib import Path

import pytest

from safe_match_intermediary.config import (
    CredentialsError,
    Settings,
    parse_credentials,
)


def test_credentials_load_and_hide_the_secret(credentials: dict) -> None:
    loaded = parse_credentials(credentials)
    assert loaded.api_url == "https://api.test.example"
    assert "test-secret" not in repr(loaded)


@pytest.mark.parametrize(
    "changes",
    [
        {"client_secret": None},
        {"client_id": ""},
        {"scopes": ["semantic-match/query"]},
        {"api_url": "http://api.test.example"},
        {"api_url": "https://user:test-secret@api.test.example"},
        {"api_url": "https://api.test.example?x=1"},
        {"api_url": "https://[test-secret"},
        {"api_url": "https://api.test.example:port"},
        {"token_url": "https://[test-secret"},
        {"token_url": "https://evil.example/oauth2/token"},
        {"token_url": "https://x.auth.us-east-1.amazoncognito.com/other"},
    ],
)
def test_invalid_credentials_are_refused(credentials: dict, changes: dict) -> None:
    changed = {k: v for k, v in {**credentials, **changes}.items() if v is not None}
    with pytest.raises(CredentialsError) as raised:
        parse_credentials(changed)
    assert "test-secret" not in str(raised.value)


def test_credentials_must_be_an_object() -> None:
    with pytest.raises(CredentialsError, match="object"):
        parse_credentials(["test-secret"])


def test_settings_come_from_the_environment(tmp_path: Path) -> None:
    env = {
        "RESCUEBOX_SAFE_MATCH_MODE": "stub",
        "RESCUEBOX_SAFE_MATCH_DATA_DIR": str(tmp_path),
        "RESCUEBOX_SAFE_MATCH_PORT": "9000",
    }
    settings = Settings.from_env(env)
    assert (settings.mode, settings.host, settings.port) == ("stub", "127.0.0.1", 9000)
    assert settings.data_dir == tmp_path
    with pytest.raises(SystemExit):
        Settings.from_env({"RESCUEBOX_SAFE_MATCH_MODE": "other"})

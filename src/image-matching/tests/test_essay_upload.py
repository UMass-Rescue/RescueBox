from unittest.mock import MagicMock, patch

import pytest
from image_matching import essay_upload
from rb.lib.safe_match import WARNINGS, SafeMatchError

ESSAYS = {letter * 64: (f"essay {letter}", f"{letter}.jpg") for letter in "abc"}


def send(waiting, failed=0, remote="ok", share_file_names=False):
    """Send ESSAYS while the queue reports each of the waiting counts in turn."""
    client, now = MagicMock(), [0]
    client.status.return_value = {"mode": "live", "remote": remote}
    client.deliveries.side_effect = [{"pending": n, "failed": failed} for n in waiting]
    with patch.object(essay_upload, "time") as time:
        time.monotonic.side_effect = lambda: now[0]
        time.sleep.side_effect = lambda seconds: now.__setitem__(0, now[0] + seconds)
        message = essay_upload.send_essays(client, ESSAYS, "x@e.org", share_file_names)
    return message, client.upload.call_args_list


def test_waits_until_umass_has_every_essay():
    message, uploads = send(waiting=[3, 1, 0])
    assert message == "3 essays sent, 0 waiting, 0 refused."
    assert len(uploads) == 3
    assert uploads[0].kwargs == {
        "sha256": "a" * 64,
        "investigator_email": "x@e.org",
        "essay_version": 1,
        "essay": "essay a",
        "file_name": None,
    }


def test_file_names_are_sent_only_when_shared():
    _, uploads = send(waiting=[0], share_file_names=True)
    assert [u.kwargs["file_name"] for u in uploads] == ["a.jpg", "b.jpg", "c.jpg"]


def test_refused_essays_fail_the_job():
    with pytest.raises(SafeMatchError, match="2 essays sent, 0 waiting, 1 refused"):
        send(waiting=[0], failed=1)


def test_gives_up_after_ten_minutes_without_progress():
    polls_per_limit = essay_upload.MAX_IDLE_SECONDS // essay_upload.POLL_SECONDS
    # One delivery halfway through restarts the limit; one poll fewer would not do.
    waiting = [3] * (polls_per_limit // 2) + [2] * (polls_per_limit + 1)
    with pytest.raises(SafeMatchError) as raised:
        send(waiting, remote="unavailable")
    reason = WARNINGS["unavailable"]
    assert str(raised.value) == f"1 essays sent, 2 waiting, 0 refused. {reason}"
    with pytest.raises(StopIteration):
        send(waiting[:-1], remote="unavailable")

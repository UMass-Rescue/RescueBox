"""Sends stored essays to UMass through the local Safe Match intermediary."""

import time

from image_matching.hashing.essay import ESSAY_VERSION
from rb.lib.job_progress import report_file_progress
from rb.lib.safe_match import SafeMatchClient, SafeMatchError, status_warning

POLL_SECONDS = 2
MAX_IDLE_SECONDS = 600


def send_essays(
    client: SafeMatchClient,
    essays: dict[str, tuple[str, str]],
    email: str,
    share_file_names: bool,
) -> str:
    """Queue each sha256's essay and file name; return once UMass has every essay."""
    for sha256, (essay, file_name) in essays.items():
        client.upload(
            sha256=sha256,
            investigator_email=email,
            essay_version=ESSAY_VERSION,
            essay=essay,
            file_name=file_name if share_file_names else None,
        )
    waiting, refused = _wait_for_delivery(client, email, list(essays))
    sent = len(essays) - waiting - refused
    summary = f"{sent} essays sent, {waiting} waiting, {refused} refused."
    warning = status_warning(client.status())
    message = f"{summary} {warning}" if warning else summary
    if waiting or refused:
        raise SafeMatchError("undelivered", message)
    return message


def _wait_for_delivery(
    client: SafeMatchClient, email: str, sha256s: list[str]
) -> tuple[int, int]:
    """Poll until nothing is waiting, or nothing has moved for MAX_IDLE_SECONDS."""
    total = fewest = len(sha256s)
    reported, deadline = 0, time.monotonic() + MAX_IDLE_SECONDS
    while True:
        counts = client.deliveries(email, sha256s)
        waiting = counts["pending"]
        if waiting < fewest:
            fewest, deadline = waiting, time.monotonic() + MAX_IDLE_SECONDS
        if not waiting or time.monotonic() >= deadline:
            return waiting, counts["failed"]
        reported = report_file_progress(None, total - waiting, total, reported)
        time.sleep(POLL_SECONDS)

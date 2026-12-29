"""Server-side job runner (spike: one worker thread, steps with n/total + ETA, cancel)."""

from __future__ import annotations

import logging
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from rb.workspace.db import jdump, q, q1, x

log = logging.getLogger("rb.workspace.jobs")

HANDLERS: dict[str, Callable[["JobContext"], dict | None]] = {}


class Canceled(Exception):
    pass


def handler(job_type: str):
    def deco(fn):
        HANDLERS[job_type] = fn
        return fn

    return deco


class JobContext:
    def __init__(self, job: dict[str, Any]):
        self.job = job
        self.id: int = job["id"]
        self.params: dict = job.get("params") or {}
        self.scope: dict | None = job.get("scope")
        self._last_write: dict[int, float] = {}
        self._done: dict[int, int] = {}
        self._total: dict[int, int] = {}
        self._t0: dict[int, float] = {}

    # --- steps -----------------------------------------------------------
    def add_step(self, label: str, total: int = 0, group: str | None = None, eta_s: float | None = None, detail: str | None = None) -> int:
        row = q1("SELECT coalesce(max(idx), -1) + 1 AS n FROM job_steps WHERE job_id = :j", j=self.id)
        idx = row["n"] if row else 0
        x(
            "INSERT INTO job_steps(job_id, idx, group_label, label, total, eta_s, detail) "
            "VALUES (:j, :i, :g, :l, :t, :e, :d)",
            j=self.id, i=idx, g=group, l=label, t=total, e=eta_s, d=detail,
        )
        self._total[idx] = total
        self._done[idx] = 0
        return idx

    def start(self, idx: int, total: int | None = None, detail: str | None = None) -> None:
        self.check_cancel()
        if total is not None:
            self._total[idx] = total
        self._t0[idx] = time.monotonic()
        x(
            "UPDATE job_steps SET status='running', started_at=now(), "
            "total=coalesce(:t, total), detail=coalesce(:d, detail) WHERE job_id=:j AND idx=:i",
            j=self.id, i=idx, t=total, d=detail,
        )

    def advance(self, idx: int, n: int = 1, detail: str | None = None) -> None:
        self._done[idx] = self._done.get(idx, 0) + n
        now = time.monotonic()
        if now - self._last_write.get(idx, 0) > 0.4 or detail:
            self._write_progress(idx, detail)
            self._last_write[idx] = now
        self.check_cancel()

    def _write_progress(self, idx: int, detail: str | None = None) -> None:
        done, total = self._done.get(idx, 0), self._total.get(idx, 0)
        eta = None
        t0 = self._t0.get(idx)
        if t0 and done > 0 and total:
            rate = (time.monotonic() - t0) / done
            eta = max(0.0, (total - done) * rate)
        x(
            "UPDATE job_steps SET done=:d, eta_s=coalesce(:e, eta_s), detail=coalesce(:det, detail) "
            "WHERE job_id=:j AND idx=:i",
            j=self.id, i=idx, d=done, e=eta, det=detail,
        )

    def finish(self, idx: int, status: str = "done", detail: str | None = None) -> None:
        if status == "done" and self._total.get(idx):
            self._done[idx] = self._total[idx]
        self._write_progress(idx, detail)
        x(
            "UPDATE job_steps SET status=:s, finished_at=now(), eta_s=0 WHERE job_id=:j AND idx=:i",
            j=self.id, i=idx, s=status,
        )

    def check_cancel(self) -> None:
        row = q1("SELECT cancel_requested FROM jobs WHERE id=:j", j=self.id)
        if row and row["cancel_requested"]:
            raise Canceled()


# --- submission / control ------------------------------------------------
def submit(job_type: str, title: str, params: dict | None = None, scope: dict | None = None,
           case_id: int | None = None, tool_key: str | None = None) -> int:
    if job_type not in HANDLERS:
        raise KeyError(f"unknown job type {job_type}")
    row = q1(
        "INSERT INTO jobs(type, title, params, scope, case_id, tool_key) "
        "VALUES (:t, :ti, CAST(:p AS jsonb), CAST(:s AS jsonb), :c, :k) RETURNING id",
        t=job_type, ti=title, p=jdump(params or {}), s=jdump(scope) if scope else None, c=case_id, k=tool_key,
    )
    _wake.set()
    return row["id"]  # type: ignore[index]


def cancel(job_id: int) -> None:
    x("UPDATE jobs SET cancel_requested = true WHERE id=:j", j=job_id)
    if x("UPDATE jobs SET status='canceled', finished_at=now() WHERE id=:j AND status='queued'", j=job_id):
        _import_ended(q1("SELECT * FROM jobs WHERE id=:j", j=job_id))  # type: ignore[arg-type]


def _import_ended(job: dict) -> None:
    """An import that was canceled or failed leaves its archive "failed", not "importing" for ever. importer.resume finishes it."""
    if job["type"] == "import":
        x("UPDATE archives SET status='failed' WHERE id=:a AND status='importing'", a=job["params"]["archive_id"])


def get_job(job_id: int) -> dict | None:
    job = q1("SELECT * FROM jobs WHERE id=:j", j=job_id)
    if job:
        job["steps"] = q("SELECT * FROM job_steps WHERE job_id=:j ORDER BY idx", j=job_id)
    return job


# --- runner ------------------------------------------------------------------
_wake = threading.Event()
_runner: threading.Thread | None = None


def _run_one(job: dict) -> None:
    fn = HANDLERS[job["type"]]
    ctx = JobContext(job)
    x("UPDATE jobs SET status='running', started_at=now() WHERE id=:j", j=job["id"])
    try:
        summary = fn(ctx)
        x(
            "UPDATE jobs SET status='succeeded', finished_at=now(), result_summary=CAST(:r AS jsonb) WHERE id=:j",
            j=job["id"], r=jdump(summary or {}),
        )
    except Canceled:
        _import_ended(job)  # before the job ends, so that a page waiting for it sees the archive as it is
        x("UPDATE jobs SET status='canceled', finished_at=now() WHERE id=:j", j=job["id"])
        x("UPDATE job_steps SET status='skipped' WHERE job_id=:j AND status IN ('pending','running')", j=job["id"])
    except (Exception, SystemExit) as exc:  # noqa: BLE001  some libraries sys.exit() on errors (spaCy downloads)
        log.exception("job %s failed", job["id"])
        _import_ended(job)
        x(
            "UPDATE jobs SET status='failed', finished_at=now(), error=:e WHERE id=:j",
            j=job["id"], e=f"{exc}\n{traceback.format_exc()[-1500:]}",
        )
        x("UPDATE job_steps SET status='failed' WHERE job_id=:j AND status='running'", j=job["id"])


def _loop() -> None:
    while True:
        job = q1(
            "UPDATE jobs SET status='running' WHERE id = ("
            "  SELECT id FROM jobs WHERE status='queued' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
            ") RETURNING *"
        )
        if job is None:
            _wake.wait(timeout=1.0)
            _wake.clear()
            continue
        _run_one(job)


def start_runner() -> None:
    global _runner
    if _runner is not None:
        return
    n = x("UPDATE jobs SET status='interrupted', finished_at=now() WHERE status='running'")
    if n:
        log.warning("%d job(s) were running when the backend stopped; marked interrupted", n)
    # archives whose import didn't finish, unless it's still waiting to run
    x("UPDATE archives a SET status='failed' WHERE a.status='importing' AND NOT EXISTS (SELECT 1 FROM jobs j "
      "WHERE j.type='import' AND j.status='queued' AND CAST(j.params->>'archive_id' AS int) = a.id)")
    _runner = threading.Thread(target=_loop, name="rb-workspace-runner", daemon=True)
    _runner.start()

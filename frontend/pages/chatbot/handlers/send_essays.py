"""Run Send Essays as a tracked job: after an ingestion, or again after a failure."""

from __future__ import annotations

import logging
from typing import Any

from nicegui import background_tasks
from rb.api.models import RequestBody, ResponseBody, TaskSchema

from frontend.chatbot.config import ChatbotConfig
from frontend.chatbot.core import ChatbotCore
from frontend.components.ui_exceptions import UI_RENDER_ERRORS
from frontend.database import JobStatus, get_job_db
from frontend.utils.image_archive_validation import (
    INGEST_ENDPOINT,
    SEND_ENDPOINT,
    ingest_label,
)
from frontend.utils.job_progress import (
    JobProgressPoller,
    cleanup_job_progress,
    init_job_progress,
)

from .job_lifecycle_service import JobLifecycleService

logger = logging.getLogger(__name__)

INGESTED_TITLE = "Ingestion complete"  # set by image_matching's ingest_images


async def send_after_ingest(
    endpoint: str,
    request_body: RequestBody,
    response_body: ResponseBody,
    job_id: str | None,
) -> None:
    """Start Send Essays if this job ingested essays and the user did not cancel it.

    Call it before the job is marked completed, which overwrites a cancellation.
    """
    if endpoint.strip("/") != INGEST_ENDPOINT or not job_id:
        return
    parameters = request_body.parameters
    ingested = getattr(response_body.root, "title", None) == INGESTED_TITLE
    job = get_job_db().get_job_in_any_case(job_id)
    if not ingested or parameters.get("essay") != "yes":
        return
    if job is None or job.status == JobStatus.CANCELED.value:
        return
    send_parameters = {
        "label": ingest_label(request_body.model_dump(mode="json")),
        "investigator_email": parameters.get("investigator_email") or "",
        "share_file_names": parameters.get("share_file_names") or "no",
    }
    await _start(send_parameters, job_id, job.userId)


async def retry_send_essays(job: dict[str, Any]) -> str | None:
    """Send the same archive again, as a new job beside the failed one."""
    root_job_id = job.get("pipelineRootJobId") or job["uid"]
    return await _start(job["request"]["parameters"], root_job_id, job["userId"])


async def _start(
    parameters: dict[str, Any], root_job_id: str, user_id: str | None
) -> str | None:
    """Create the job, grouped with root_job_id in the Jobs list, and run it."""
    core, lifecycle = ChatbotCore(ChatbotConfig()), JobLifecycleService()
    request_body = RequestBody(inputs={}, parameters=parameters)
    job_id = await lifecycle.create_tracked_job(
        request_body,
        SEND_ENDPOINT,
        await _task_schema(core),
        pipeline_total_steps=None,
        pipeline_root_job_id=root_job_id,
        user_id=user_id,
    )
    if job_id:
        init_job_progress(job_id)
        background_tasks.create(_run(core, lifecycle, job_id, request_body))
    return job_id


async def _task_schema(core: ChatbotCore) -> TaskSchema:
    """An empty schema if the backend is down, so that the job still shows why."""
    try:
        return await core.get_task_schema_from_endpoint(SEND_ENDPOINT)
    except Exception as error:
        logger.warning("No Send Essays schema: %s", type(error).__name__)
        return TaskSchema(inputs=[], parameters=[])


async def _run(
    core: ChatbotCore,
    lifecycle: JobLifecycleService,
    job_id: str,
    request_body: RequestBody,
) -> None:
    poller = JobProgressPoller(job_id)
    poller.start()
    outcome = {"job_id": job_id, "conversation_id": None, "endpoint": SEND_ENDPOINT}
    try:
        response = await core.submit_job(request_body, SEND_ENDPOINT, job_id=job_id)
        await lifecycle.complete_successful_submission(
            response_body=response, **outcome
        )
    except UI_RENDER_ERRORS as error:
        await lifecycle.mark_submission_failed(message=str(error), **outcome)
    finally:
        await poller.stop()
        cleanup_job_progress(job_id)
        await core.close()

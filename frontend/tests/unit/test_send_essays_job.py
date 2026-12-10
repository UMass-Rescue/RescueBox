# type: ignore
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from rb.api.models import DirectoryInput, Input, RequestBody, ResponseBody, TextResponse

from frontend.components.jobs import row as row_module
from frontend.database.job_db import JobDB
from frontend.pages.chatbot.handlers import JobSubmissionOrchestrator, send_essays
from frontend.utils.image_archive_validation import INGEST_ENDPOINT, SEND_ENDPOINT

SEND_PARAMETERS = {
    "label": "folder",
    "investigator_email": "x@example.org",
    "share_file_names": "no",
}


def ingest_request(folder, **parameters) -> RequestBody:
    path = Input(root=DirectoryInput(path=str(folder)))
    defaults = {**SEND_PARAMETERS, "label": "", "essay": "yes"}
    return RequestBody(
        inputs={"input_dir": path}, parameters={**defaults, **parameters}
    )


def result(title: str = "Ingestion complete") -> ResponseBody:
    return ResponseBody(root=TextResponse(value="3 files.", title=title))


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "folder"
    path.mkdir()
    return path


@pytest.fixture
def job_db(tmp_path):
    db = JobDB(str(tmp_path / "jobs.db"))
    with patch.object(send_essays, "get_job_db", return_value=db):
        yield db


async def create_job(db, **fields):
    return await db.create_job(
        request_body=RequestBody(inputs={}, parameters=SEND_PARAMETERS),
        task_schema={"inputs": [], "parameters": []},
        **fields,
    )


@pytest.fixture
def start():
    with patch.object(send_essays, "_start", AsyncMock()) as mock:
        yield mock


async def test_orchestrator_follows_an_ingestion_with_send_essays(
    folder, job_db, start
):
    job = await create_job(job_db, endpoint=INGEST_ENDPOINT, user_id="case-1")
    orchestrator = JobSubmissionOrchestrator(MagicMock())
    orchestrator.lifecycle = AsyncMock()
    await orchestrator._run_successful_submit(
        request_body=ingest_request(folder),
        endpoint=INGEST_ENDPOINT,
        task_schema=MagicMock(),
        target_container=MagicMock(),
        core=MagicMock(submit_job=AsyncMock(return_value=result())),
        remaining_calls=None,
        conversation_id=None,
        job_id=job.uid,
        loading_row=None,
    )
    start.assert_awaited_once_with(SEND_PARAMETERS, job.uid, "case-1")


async def test_send_essays_does_not_follow_other_outcomes(folder, job_db, start):
    job = await create_job(job_db, endpoint=INGEST_ENDPOINT)
    request, uid = ingest_request(folder), job.uid
    follow = send_essays.send_after_ingest
    await follow("audio/transcribe", request, result(), uid)
    await follow(INGEST_ENDPOINT, request, result("Label already in use"), uid)
    await follow(INGEST_ENDPOINT, ingest_request(folder, essay="no"), result(), uid)
    await job_db.update_job_status(uid, "Canceled")
    await follow(INGEST_ENDPOINT, request, result(), uid)
    start.assert_not_awaited()


@pytest.mark.parametrize(
    "submit,status,text",
    [
        (AsyncMock(return_value=result("Essays sent")), "Completed", ""),
        (
            AsyncMock(side_effect=RuntimeError("UMass is down")),
            "Failed",
            "UMass is down",
        ),
    ],
)
async def test_retry_runs_a_new_job_beside_the_failed_one(
    job_db, monkeypatch, submit, status, text
):
    core = MagicMock(submit_job=submit, close=AsyncMock())
    core.get_task_schema_from_endpoint = AsyncMock(side_effect=OSError)
    monkeypatch.setattr(send_essays, "ChatbotCore", lambda _config: core)
    failed = await create_job(
        job_db,
        endpoint=SEND_ENDPOINT,
        pipeline_root_job_id="JOB_ingest",
        user_id="case-1",
    )
    started = []
    monkeypatch.setattr(send_essays.background_tasks, "create", started.append)
    service = "frontend.pages.chatbot.database_service.get_job_db"
    with patch(service, return_value=job_db):
        uid = await send_essays.retry_send_essays(failed.model_dump(mode="json"))
        await started[0]
    job = job_db.get_job_by_uid_sync(uid)
    assert uid != failed.uid
    assert (job.status, job.statusText or "") == (status, text)
    assert job.pipelineRootJobId == "JOB_ingest"
    assert submit.await_args.args[0].parameters == SEND_PARAMETERS
    core.close.assert_awaited_once()


@pytest.mark.parametrize(
    "status,retry,shown",
    [("Failed", True, True), ("Failed", False, False), ("Completed", True, False)],
)
def test_retry_button_is_only_for_failed_jobs(monkeypatch, status, retry, shown):
    ui = MagicMock()
    monkeypatch.setattr(row_module, "ui", ui)
    monkeypatch.setattr(row_module, "append_job_status_icon_and_label", MagicMock())
    job = {"uid": "JOB_1", "status": status}
    row_module.render_job_row(MagicMock(), job, on_retry=MagicMock() if retry else None)
    labels = [call.args[0] for call in ui.button.call_args_list]
    assert ("Retry" in labels) is shown

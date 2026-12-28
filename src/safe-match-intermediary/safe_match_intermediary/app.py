"""HTTP API of the Safe Match intermediary: validate, queue uploads, proxy queries."""

import asyncio
import json
import logging
import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TypeVar

import httpx
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .config import Credentials, CredentialsError, Settings, parse_credentials
from .outbox import Outbox, Worker
from .remote import Remote, RemoteError
from .schemas import InvalidRequest, validate_query, validate_upload
from .stub import STUB_CREDENTIALS, FakeApi

logger = logging.getLogger(__name__)
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
MAX_BODY_BYTES = 64 * 1024
TOKEN_FILE = "unlock-token"
TOKEN_HEADER = "X-Unlock-Token"
REMOTE_ERRORS = {
    "unauthorized": (
        "remote_unauthorized",
        "UMass rejected this server's credentials.",
    ),
    "forbidden": ("remote_forbidden", "This server's credentials lack a needed scope."),
    "unavailable": ("remote_unavailable", "UMass Safe Matching is unavailable; retry."),
}
router = APIRouter()
T = TypeVar("T")


class ApiError(Exception):
    """An error response whose message never repeats request values."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        fields: list[str] | None = None,
        request_id: str | None = None,
    ):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.fields, self.request_id = fields or [], request_id


class Services:
    """The queue, and the connection to UMass once an administrator unlocks it."""

    def __init__(
        self,
        settings: Settings,
        outbox: Outbox,
        http: httpx.AsyncClient,
        unlock_token: str | None,
    ):
        self.settings, self.outbox, self.http = settings, outbox, http
        self.unlock_token = unlock_token
        self.remote: Remote | None = None
        self.worker: Worker | None = None
        self.tasks: list[asyncio.Task] = []
        self.lock = asyncio.Lock()

    async def connect(self, credentials: Credentials) -> None:
        """Start delivering with these credentials, in place of any earlier ones."""
        async with self.lock:
            await self.disconnect()
            self.remote = Remote(credentials, self.http)
            self.worker = Worker(self.outbox, self.remote)
            jobs = [self.worker.run(), self.remote.watch()]
            self.tasks = [asyncio.create_task(job) for job in jobs]

    async def disconnect(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


def create_app(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with _running(settings, transport) as services:
            app.state.services = services
            yield

    app = FastAPI(debug=False, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    app.middleware("http")(_catch_all)
    app.add_exception_handler(ApiError, _error_response)
    app.include_router(router)
    return app


@asynccontextmanager
async def _running(
    settings: Settings, transport: httpx.AsyncBaseTransport | None
) -> AsyncIterator[Services]:
    stub = settings.mode == "stub"
    if stub:
        transport = transport or httpx.MockTransport(FakeApi())
    timeout = httpx.Timeout(30, connect=5)
    async with httpx.AsyncClient(transport=transport, timeout=timeout) as http:
        outbox = Outbox(None if stub else settings.data_dir / "outbox.db")
        token = None if stub else _new_token(settings.data_dir / TOKEN_FILE)
        services = Services(settings, outbox, http, token)
        if stub:
            await services.connect(STUB_CREDENTIALS)
        else:
            logger.warning("locked until an administrator enters the credentials")
        try:
            yield services
        finally:
            await services.disconnect()
            outbox.close()


def _new_token(path: Path) -> str:
    """A token for this run, in a new file that only this user can read."""
    token = secrets.token_urlsafe(32)
    path.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(token)
    return token


@router.post("/v1/upload", status_code=202)
async def upload(request: Request) -> dict:
    services: Services = request.app.state.services
    item = await read_json(request, validate_upload)
    services.outbox.put(item)
    if services.worker:
        services.worker.wake.set()
    return {
        "sha256": item["sha256"],
        "essay_version": item["essay_version"],
        "delivery": "queued",
    }


@router.post("/v1/query")
async def query(request: Request) -> dict:
    remote = request.app.state.services.remote
    if remote is None:
        message = "Safe Match is locked; ask your administrator to unlock it."
        raise ApiError(503, "locked", message)
    item = await read_json(request, validate_query)
    try:
        return await remote.query(item)
    except RemoteError as error:
        raise _from_remote(error) from None


@router.get("/v1/status")
async def status(request: Request) -> dict:
    services: Services = request.app.state.services
    return {
        "service": "safe-match-intermediary",
        "version": __version__,
        "mode": services.settings.mode,
        "remote": services.remote.state if services.remote else "locked",
        "outbox": services.outbox.counts(),
    }


@router.post("/v1/unlock")
async def unlock(request: Request) -> dict:
    """Take the UMass credentials into memory; they are never written anywhere.

    The token shows that the caller can read the data directory. Without it, any
    local user could point the queued essays at a server of their own.
    """
    services: Services = request.app.state.services
    if services.unlock_token is None:
        raise ApiError(409, "stub_mode", "Stub mode uses no credentials.")
    given = request.headers.get(TOKEN_HEADER, "")
    if not secrets.compare_digest(given.encode(), services.unlock_token.encode()):
        raise ApiError(403, "wrong_unlock_token", "The unlock token is wrong.")
    try:
        credentials = await read_json(request, parse_credentials)
    except CredentialsError as error:
        raise ApiError(400, "invalid_credentials", str(error)) from None
    await services.connect(credentials)
    logger.info("unlocked")
    return await status(request)


async def read_json(request: Request, validate: Callable[[object], T]) -> T:
    """Parse a JSON body; other media types could be sent cross-site without CORS."""
    media_type = request.headers.get("content-type", "").split(";")[0].strip()
    if media_type.lower() != "application/json":
        raise ApiError(415, "unsupported_media_type", "Send application/json.")
    try:
        body = json.loads(await _body(request))
        # Escapes can smuggle in lone surrogates, which cannot be stored or sent.
        json.dumps(body, ensure_ascii=False).encode()
    except ValueError:
        raise ApiError(
            400, "invalid_json", "The body must be valid JSON and Unicode."
        ) from None
    try:
        return validate(body)
    except InvalidRequest as error:
        raise ApiError(400, "invalid_request", error.message, error.fields) from None


async def _body(request: Request) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise ApiError(413, "payload_too_large", "The request body is too large.")
    return body


def _from_remote(error: RemoteError) -> ApiError:
    if error.kind == "rejected":
        status = error.status or 400
        return ApiError(
            status, error.code, error.message, error.fields, error.request_id
        )
    code, message = REMOTE_ERRORS[error.kind]
    return ApiError(503, code, message, request_id=error.request_id)


async def _error_response(request: Request, error: ApiError) -> JSONResponse:
    body: dict = {"code": error.code, "message": error.message}
    if error.fields:
        body["details"] = {"fields": error.fields}
    if error.request_id:
        body["request_id"] = error.request_id
    return JSONResponse({"error": body}, status_code=error.status)


async def _catch_all(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Log only the exception type: messages and tracebacks can hold request data."""
    try:
        return await call_next(request)
    except Exception as error:
        logger.error("request_failed %s", type(error).__name__)
        body = {"error": {"code": "internal_error", "message": "Unexpected failure."}}
        return JSONResponse(body, status_code=500)

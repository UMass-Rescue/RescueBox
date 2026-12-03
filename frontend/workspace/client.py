"""The only way the new workspace pages reach the backend (async httpx)."""

from __future__ import annotations

import os
from typing import Any

import httpx

API = os.environ.get("RB_WORKSPACE_API", "http://127.0.0.1:8010/api/workspace")


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


_clients: dict[int, httpx.AsyncClient] = {}


def _c() -> httpx.AsyncClient:
    """One client per event loop (the NiceGUI test plugin uses a fresh loop per test)."""
    import asyncio

    key = id(asyncio.get_running_loop())
    if key not in _clients:
        _clients[key] = httpx.AsyncClient(base_url=API, timeout=60.0)
    return _clients[key]


async def _req(method: str, path: str, **kw: Any) -> Any:
    r = await _c().request(method, path, **kw)
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:  # noqa: BLE001
            detail = r.text
        raise ApiError(r.status_code, str(detail))
    ct = r.headers.get("content-type", "")
    return r.json() if "json" in ct else r.text


async def get(path: str, /, **params: Any) -> Any:
    return await _req("GET", path, params={k: v for k, v in params.items() if v is not None})


async def post(path: str, body: Any = None) -> Any:
    return await _req("POST", path, json=body or {})


async def put(path: str, body: Any = None) -> Any:
    return await _req("PUT", path, json=body or {})


async def patch(path: str, body: Any = None) -> Any:
    return await _req("PATCH", path, json=body or {})


async def delete(path: str, /, body: Any = None, **params: Any) -> Any:
    return await _req("DELETE", path, json=body, params=params or None)


def thumb(sha: str) -> str:
    return f"{API}/files/{sha}/thumb"


def full(sha: str) -> str:
    return f"{API}/files/{sha}/full"

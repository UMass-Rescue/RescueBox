"""Standalone backend for the spike (P0 mounts the same router inside rb-api).

Run: uvicorn rb.workspace.server:app --port 8010
"""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Import job handlers so they register.
from rb.workspace import deletion, exporters, guide_report, guided_tools, importer, review, tools, transforms  # noqa: F401
from rb.workspace.api import router
from rb.workspace.db import init_schema
from rb.workspace.jobs import start_runner

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_schema()
    start_runner()
    threading.Thread(target=transforms.warm_availability, name="warm-availability", daemon=True).start()
    yield


app = FastAPI(title="RescueBox workspace (spike)", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(router, prefix="/api/workspace")

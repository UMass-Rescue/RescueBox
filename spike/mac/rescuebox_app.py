"""Standalone RescueBox (spike) for macOS: one app, with the client and the server as separate processes.

    RescueBox.app             client: starts the server process, waits until it answers, then opens
                              the UI in a native window. Quitting the window stops the server.
    RescueBox.app --server    server: starts the bundled Postgres (pgserver, includes pgvector),
                              then the workspace API. Stops Postgres when it exits.

Everything lives in ~/.rescuebox/app (database, thumbnails, derived files, logs). The path must not
contain spaces: pgserver passes the socket folder to Postgres unquoted.

Run from a checkout (after `source spike/env.sh`):  $RB_PY spike/mac/rescuebox_app.py
"""

from __future__ import annotations

import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

APP_DIR = Path(os.environ.get("RESCUEBOX_APP_DIR", str(Path.home() / ".rescuebox" / "app"))).expanduser()
LOG_DIR = APP_DIR / "logs"
API_PORT = int(os.environ.get("RESCUEBOX_APP_API_PORT", "8015"))
UI_PORT = int(os.environ.get("RESCUEBOX_APP_UI_PORT", "8095"))
API_URL = f"http://127.0.0.1:{API_PORT}/api/workspace"
SERVER_START_TIMEOUT_S = 180


def _self_cmd(*args: str) -> list[str]:
    """Command that re-runs this program (the frozen executable, or python + this file)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, os.path.abspath(__file__), *args]


def _resource_root() -> Path:
    """Folder holding bundled data files (frontend/icons, …)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Server process
# ---------------------------------------------------------------------------
def _start_postgres():
    import pgserver
    from sqlalchemy.engine import URL

    pgdata = APP_DIR / "pgdata"
    # pgserver only stops Postgres when the exiting process is the last one in this list, and it never
    # drops processes that died. RescueBox has exactly one server process, so start from an empty list.
    (pgdata / ".handle_pids.json").unlink(missing_ok=True)
    pg = pgserver.get_server(pgdata, cleanup_mode="stop")
    if "1" not in pg.psql("SELECT 1 FROM pg_database WHERE datname = 'rescuebox';"):
        pg.psql("CREATE DATABASE rescuebox;")
    info = pg.get_postmaster_info()
    query = {"host": str(info.socket_dir)} if info.socket_dir else {}
    url = URL.create(
        "postgresql+psycopg2", username="postgres", database="rescuebox",
        host=None if info.socket_dir else "127.0.0.1", port=None if info.socket_dir else info.port, query=query,
    )
    return pg, url.render_as_string(hide_password=False)


def _stop_postgres(pg) -> None:
    from pgserver._commands import pg_ctl

    pg.cleanup()  # releases pgserver's handle (stops Postgres if the handle list is consistent)
    try:
        if pg.get_pid() is not None:
            pg_ctl(["-w", "stop"], pgdata=pg.pgdata)
    except Exception:  # noqa: BLE001  already stopped
        pass


def _exit_with_parent() -> None:
    """Stop the server if the client goes away without stopping it (crash, force quit)."""
    parent = os.getppid()
    while True:
        time.sleep(2)
        if os.getppid() != parent:
            os.kill(os.getpid(), signal.SIGTERM)
            return


def run_server() -> None:
    # Always the app's own folder: from a checkout, spike/env.sh exports the dev spike's data folder, and the app's
    # database must never be paired with another installation's files.
    os.environ["RESCUEBOX_SPIKE_DATA"] = str(APP_DIR)
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    # Headless plotting: inside a .app, matplotlib otherwise picks the Cocoa backend, which blocks when a
    # plugin imports pyplot from a job thread (face detection does).
    os.environ["MPLBACKEND"] = "Agg"
    # `kill -USR1 <server pid>` writes every thread's Python stack to server.log (for hangs).
    import faulthandler

    faulthandler.register(signal.SIGUSR1, all_threads=True)
    pg, url = _start_postgres()
    os.environ["DATABASE_URL"] = url
    threading.Thread(target=_exit_with_parent, name="exit-with-parent", daemon=True).start()
    try:
        from contextlib import asynccontextmanager

        import uvicorn

        from rb.workspace.server import app  # reads DATABASE_URL on import

        # Stop Postgres as the last step of the API's shutdown: on SIGTERM uvicorn re-raises the
        # signal after shutting down, so code after uvicorn.run() (and atexit) never runs.
        api_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(a):
            async with api_lifespan(a):
                yield
            _stop_postgres(pg)

        app.router.lifespan_context = lifespan
        uvicorn.run(app, host="127.0.0.1", port=API_PORT, log_level="info")
    finally:
        _stop_postgres(pg)  # startup failures; a no-op once Postgres is stopped


# ---------------------------------------------------------------------------
# Client process
# ---------------------------------------------------------------------------
def _server_ready() -> bool:
    try:
        with urllib.request.urlopen(API_URL + "/health", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _fail(message: str) -> None:
    """Show a macOS alert (the app has no terminal) and exit."""
    print(message, file=sys.stderr)
    script = f'display alert "RescueBox could not start" message {_applescript_str(message)} as critical'
    subprocess.run(["osascript", "-e", script], check=False)
    sys.exit(1)


def _applescript_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def run_client() -> None:
    os.environ["RB_WORKSPACE_API"] = API_URL
    os.environ["NICEGUI_STORAGE_PATH"] = str(APP_DIR / "nicegui")

    server_log = open(LOG_DIR / "server.log", "a", buffering=1)  # noqa: SIM115
    server_log.write(f"\n===== start {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    if _server_ready():
        _fail(f"Another RescueBox server is already running on port {API_PORT}. Quit it and try again.")
    server = subprocess.Popen(_self_cmd("--server"), stdout=server_log, stderr=subprocess.STDOUT)

    def stop_server() -> None:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()

    deadline = time.time() + SERVER_START_TIMEOUT_S
    while not _server_ready():
        if server.poll() is not None:
            _fail(f"The RescueBox server stopped while starting. See {LOG_DIR / 'server.log'}")
        if time.time() > deadline:
            stop_server()
            _fail(f"The RescueBox server did not start within {SERVER_START_TIMEOUT_S} s. See {LOG_DIR / 'server.log'}")
        time.sleep(0.5)

    from nicegui import app, ui

    import frontend.workspace.main  # noqa: F401  registers the pages

    icons = _resource_root() / "frontend" / "icons"
    app.add_static_files("/icons", str(icons))
    app.on_shutdown(stop_server)
    # Keep cookies between launches so the open case and other per-user state are remembered.
    app.native.start_args["private_mode"] = False
    app.native.start_args["storage_path"] = str(APP_DIR / "webview")
    try:
        ui.run(
            title="RescueBox",
            port=UI_PORT,
            native=True,
            window_size=(1440, 960),
            reload=False,
            show=False,
            storage_secret="rescuebox-app-local",
            favicon=str(icons / "favicon.png"),
            reconnect_timeout=30,
        )
    finally:
        stop_server()


def main() -> None:
    for d in (APP_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if "--server" in sys.argv:
        run_server()
        return
    if getattr(sys, "frozen", False):  # no terminal: keep the client's output too
        sys.stdout = sys.stderr = open(LOG_DIR / "client.log", "a", buffering=1)  # noqa: SIM115
    run_client()


if __name__ == "__main__":
    multiprocessing.freeze_support()  # NiceGUI's native window runs in a child process
    main()

"""Real Uvicorn/SIGTERM smoke test with loopback SSE and synthetic ASGI only.

No app.main startup, service manager, production DB or upstream model is used.
Run separately from the socket/subprocess-denying offline regression runner.
"""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

BACKEND = Path(__file__).resolve().parents[1]


def child(socket_fd: int, marker: str):
    sys.path.insert(0, str(BACKEND))
    from fastapi import FastAPI
    from fastapi.responses import StreamingResponse
    import uvicorn
    from app import mybot_events, mybot_stream
    from app.runtime_shutdown import begin_shutdown, install_shutdown_signal_handlers, reset_shutdown_state

    mybot_events.backfill_running_runs = lambda _uid: None
    mybot_events.reset_user_event_hub()
    meta = {"seq": 1, "kind": "meta", "execution": "local"}
    mybot_stream._load_public_stream_snapshot = lambda *_a, **_kw: ([meta], False, [])
    mybot_stream._public_initial_stream_plan = lambda _rid: (None, None)

    @asynccontextmanager
    async def lifespan(_app):
        reset_shutdown_state()
        restore = install_shutdown_signal_handlers()
        try:
            yield
        finally:
            begin_shutdown("lifespan")
            Path(marker).write_text("shutdown-complete", encoding="utf-8")
            restore()

    app = FastAPI(lifespan=lifespan)
    @app.get("/health")
    async def health():
        return {"status": "ok"}
    @app.get("/events")
    async def events():
        return StreamingResponse(mybot_events.iter_user_sse(42, ping_sec=180), media_type="text/event-stream")
    @app.get("/run")
    async def run():
        return StreamingResponse(mybot_stream.iter_run_sse(42), media_type="text/event-stream")

    # Deliberately retain Uvicorn's unbounded graceful timeout. The process must
    # exit because real streams finish cooperatively, not because of a timeout.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0,
        access_log=False, timeout_graceful_shutdown=None))
    inherited = socket.socket(fileno=socket_fd)
    server.run(sockets=[inherited])


def run_test() -> dict:
    connections = []
    with tempfile.TemporaryDirectory(prefix="myfund-sigterm-local.") as directory:
        root = Path(directory)
        marker = root / "shutdown.txt"
        env = {**os.environ, "MYFUND_DISABLE_DOTENV": "1", "DB_ENGINE": "sqlite",
            "DB_PATH": str(root / "unused.sqlite"), "MYFUND_ARTIFACTS_ROOT": str(root / "artifacts"),
            "MYFUND_ALLOW_DEV_SECRET": "1", "JWT_SECRET": "synthetic-local-sigterm-test",
            "MYFUND_AGIM_ENABLED": "0", "MYFUND_SCHEDULER_ENABLED": "0", "MYFUND_IFUND_MCP_ENABLED": "0",
            "PYTHONDONTWRITEBYTECODE": "1"}
        with socket.socket() as listener, (root / "server.log").open("w+") as log:
            listener.bind(("127.0.0.1", 0))
            listener.listen(16)
            port = listener.getsockname()[1]
            proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--child",
                "--socket-fd", str(listener.fileno()), "--marker", str(marker)],
                env=env, cwd=str(BACKEND), pass_fds=(listener.fileno(),), stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 12
                while True:
                    probe = http.client.HTTPConnection("127.0.0.1", port, timeout=.5)
                    try:
                        probe.request("GET", "/health")
                        if probe.getresponse().status == 200:
                            break
                    except (OSError, http.client.HTTPException):
                        if proc.poll() is not None or time.monotonic() > deadline:
                            raise RuntimeError("local ASGI child did not become ready")
                        time.sleep(.05)
                    finally:
                        probe.close()
                for path in ("/events", "/run"):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    connections.append(connection)
                    connection.request("GET", path)
                    response = connection.getresponse()
                    assert response.status == 200
                    for _ in range(8):
                        if response.readline().startswith(b"data:"):
                            break
                    else:
                        raise AssertionError("stream did not start")
                    connections.append(response)
                started = time.monotonic()
                proc.send_signal(signal.SIGTERM)
                return_code = proc.wait(timeout=8)
                duration = time.monotonic() - started
                log.flush(); log.seek(0)
                logs = log.read()
                assert marker.read_text(encoding="utf-8") == "shutdown-complete"
                assert "Application shutdown complete" in logs
                assert return_code in (0, -signal.SIGTERM, 128 + signal.SIGTERM)
                assert duration < 5
                return {"open_sse_connections": 2, "signal": "SIGTERM", "shutdown_seconds": round(duration, 3),
                    "return_code": return_code, "lifespan_completed": True, "sigkill_used": False,
                    "uvicorn_graceful_timeout": None, "scope": "loopback_synthetic_ASGI_no_production_IO"}
            finally:
                for connection in connections:
                    connection.close()
                if proc.poll() is None:
                    proc.kill()  # Failure cleanup affects only this private test child.
                    proc.wait(timeout=3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--socket-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--marker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        child(args.socket_fd, args.marker)
    else:
        print(json.dumps(run_test(), ensure_ascii=False, indent=2))

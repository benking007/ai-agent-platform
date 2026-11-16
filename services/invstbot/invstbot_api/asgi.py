"""ASGI entrypoint for the InvstBot API deployment unit.

The handlers still live in the ``app`` package under ``services/myfund``;
this unit owns the InvstBot profile of that app (routes, ``/api/v1``, CORS,
branding). Split ``api`` mounts durable admission only; ``control`` owns one
database lease and all legacy producers. ``combined`` retains the old single
process deployment. Gateway has a separate private factory and imports no main.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

MYFUND_DIR = Path(
    os.getenv("INVSTBOT_APP_DIR")
    or Path(__file__).resolve().parents[2] / "myfund"
).resolve()
if str(MYFUND_DIR) not in sys.path:
    sys.path.insert(0, str(MYFUND_DIR))

from app.main import build_app  # noqa: E402
from invstbot_api.harness.bootstrap import install  # noqa: E402

install()
app = build_app("invstbot")
from invstbot_api.readiness import install_readiness  # noqa: E402

install_readiness(app)

"""ASGI entrypoint for the InvstBot API deployment unit.

The handlers still live in the ``app`` package under ``services/myfund``;
this unit owns the InvstBot profile of that app (routes, ``/api/v1``, CORS,
branding).  Run it instead of ``app.main:app``, never alongside it against
the same database: startup recovery assumes a single instance.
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

app = build_app("invstbot")

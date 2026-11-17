"""ASGI entrypoint for the InvstBot API deployment unit.

Split ``api`` mounts durable admission only; ``control`` owns one database
lease and all producers. ``combined`` retains the single process deployment.
Gateway has a separate private factory and imports no main.
"""
from __future__ import annotations

from app.main import build_app
from invstbot_api.harness.bootstrap import install

install()
app = build_app()
from invstbot_api.readiness import install_readiness  # noqa: E402

install_readiness(app)

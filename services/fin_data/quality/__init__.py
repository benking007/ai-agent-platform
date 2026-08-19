#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 3 质量巡检：五维检查 + 自动补全 + 告警。"""

from quality.quality_runner import run_daily_check  # noqa: F401
from quality.quality_store import seed_default_checks  # noqa: F401

__all__ = ["run_daily_check", "seed_default_checks"]

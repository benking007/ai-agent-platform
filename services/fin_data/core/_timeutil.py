# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone


def beijing_now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()

# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone

BJ_TZ = timezone(timedelta(hours=8))


def beijing_now_iso() -> str:
    return datetime.now(BJ_TZ).isoformat()

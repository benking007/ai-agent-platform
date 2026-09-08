"""把可寻址的 screen SQL fixture 加载到全新 SQLite 文件。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

JOB181_FIXTURE_NAME = "job181_breakout_20d"
JOB181_REQUESTED_AS_OF = "2026-09-07"
JOB181_DATA_AS_OF = "2026-09-04"

_FIXTURE_DIR = Path(__file__).resolve().parent
_FIXTURES = {
    JOB181_FIXTURE_NAME: _FIXTURE_DIR / f"{JOB181_FIXTURE_NAME}.sql",
}


def load_screen_fixture(db_path: str | Path, fixture_name: str) -> str:
    """将命名 fixture 装入空 SQLite 文件，并返回数据库路径。"""

    try:
        fixture_path = _FIXTURES[fixture_name]
    except KeyError as exc:
        available = ", ".join(sorted(_FIXTURES))
        raise ValueError(
            f"未知 screen fixture: {fixture_name}; 可用: {available}"
        ) from exc

    target = Path(db_path)
    if target.exists() and target.stat().st_size:
        raise FileExistsError(f"screen fixture 只允许写入空数据库: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    sql = fixture_path.read_text(encoding="utf-8")
    with sqlite3.connect(target) as conn:
        conn.executescript(sql)
    return str(target)

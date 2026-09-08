"""确定性选股 fixture 的公开加载接口。"""

from tests.fixtures.screen.loader import (
    JOB181_DATA_AS_OF,
    JOB181_FIXTURE_NAME,
    JOB181_REQUESTED_AS_OF,
    load_screen_fixture,
)

__all__ = [
    "JOB181_DATA_AS_OF",
    "JOB181_FIXTURE_NAME",
    "JOB181_REQUESTED_AS_OF",
    "load_screen_fixture",
]

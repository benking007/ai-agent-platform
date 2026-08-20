"""pytest 夹具：测试期间隔离 agent_chat 文件日志。

背景：agent_chat 的 boom 系列测试（test_run_agent_loop_* 异常路径、event_generator
异常等）会真实触发 logger.exception，把 traceback 写进线上
~/.system-dashboard/agent-chat.log（只读运行期日志，0600 rotating 1MB×3），污染
会话收口观测。

本夹具不改 agent_chat.py 的日志初始化逻辑（线上行为不变），仅复用模块自带的
configure_agent_chat_file_log() 重复配置能力，在夹具层把文件 handler 重定向到
pytest tmp_path，每个测试结束后恢复默认路径。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(_DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(_DASHBOARD_DIR))

from api.agent_chat import configure_agent_chat_file_log  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_agent_chat_file_log(tmp_path: Path):
    """每个测试前把 agent_chat 文件日志指向 tmp_path，测试后恢复线上路径。"""
    configure_agent_chat_file_log(tmp_path / "agent-chat-test.log")
    yield
    configure_agent_chat_file_log()  # 恢复默认 ~/.system-dashboard/agent-chat.log

"""任务脚本子进程的统一入口：环境白名单 + 进程组超时清理。

``scripts_runner.run_script``（运行期）与 ``build_planner._dry_run_fetch``
（构建期试跑）共用同一份策略，避免任一条路径把服务的 JWT / 数据库口令 /
模型供应商密钥整份环境继承给可能由模型生成的脚本。
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Mapping
from pathlib import Path

from . import config

# task.json args.env 不得覆盖解释器/动态链接搜索路径。
BLOCKED_SCRIPT_ENV = frozenset(
    {
        "PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "DYLD_FRAMEWORK_PATH",
    }
)

# 任务包中的脚本可能由模型生成。子进程默认继承整个服务环境会把 JWT、数据库
# 密码和模型供应商密钥一并暴露给脚本。这里只保留运行与访问既定数据服务所需的
# 最小集合；任务运行期参数仍通过 extra_env 显式注入。
INHERITED_SCRIPT_ENV = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TMPDIR",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "MYFUND_FIN_DATA_BASE",
        "FIN_DATA_BASE_URL",
        "FINANCEDB_API_KEY",
        "FINANCEDB_BASE_URL",
        "MYFUND_IFUND_BASE",
        # iFund 的任务专用凭证是脚本调用该数据服务所必需的；其它服务密钥不继承。
        "MYFUND_IFUND_TOKEN",
    }
)

# trend_scan、stock_meta、redk_guard 和 tasksdk.FinDataClient 仍读取这两项。
# 例行脚本 tech_snapshot / metals_snapshot 不读，启动时从环境里去掉。
_LEGACY_BASE_ENV = frozenset({"MYFUND_FIN_DATA_BASE", "FIN_DATA_BASE_URL"})
_ROUTINE_SCRIPTS = frozenset({"tech_snapshot", "metals_snapshot"})


def is_routine_script(script_path: str | None) -> bool:
    path = Path(str(script_path or ""))
    if path.stem in _ROUTINE_SCRIPTS:
        return True
    return path.name == "main.py" and path.parent.name in _ROUTINE_SCRIPTS


def without_legacy_bases(env: dict[str, str], script_path: str | None) -> dict[str, str]:
    if not is_routine_script(script_path):
        return env
    for key in _LEGACY_BASE_ENV:
        env.pop(key, None)
    return env


def sanitize_script_env(extra_env: Mapping[str, object]) -> dict[str, str]:
    """丢掉会改写解释器/加载路径的键，其余透传给脚本子进程。"""
    return {
        str(key): str(value)
        for key, value in extra_env.items()
        if str(key).upper() not in BLOCKED_SCRIPT_ENV
    }


def script_base_env(source: Mapping[str, str]) -> dict[str, str]:
    """从服务环境构造任务脚本最小环境，避免无关凭证随子进程泄漏。"""
    return {
        key: str(source[key])
        for key in INHERITED_SCRIPT_ENV
        if key in source and source[key] is not None
    }


def script_subprocess_env(
    extra_env: Mapping[str, object] | None = None,
    script_path: str | None = None,
) -> dict[str, str]:
    """任务脚本子进程的完整环境：白名单继承 + 显式注入 + 固定 PYTHONPATH。"""
    extra = sanitize_script_env(extra_env or {})
    if is_routine_script(script_path):
        for key in _LEGACY_BASE_ENV:
            extra.pop(key, None)
    env = script_base_env(os.environ)
    env.update(extra)
    without_legacy_bases(env, script_path)
    service = str(config.SERVICE_DIR)
    app_dir = str(config.SERVICE_DIR / "app")
    # 固定服务 PYTHONPATH，禁止 task.json env 覆盖。
    env["PYTHONPATH"] = os.pathsep.join([service, app_dir])
    # 子进程 import app.config 时禁止回读服务 .env，否则 JWT 等会打穿白名单。
    env["MYFUND_DISABLE_DOTENV"] = "1"
    return env


def kill_process_group(child: subprocess.Popen) -> None:
    """连同子孙进程一起结束；脚本可能 fork 出继承了 stdout 管道的后代。"""
    if os.name == "posix":
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif child.poll() is None:
        child.kill()
    child.communicate()


def spawn_task_script(
    argv: list[str],
    extra_env: Mapping[str, object] | None,
    timeout_sec: float,
) -> subprocess.CompletedProcess:
    """跑一次脚本子进程并等待结束；超时抛 ``subprocess.TimeoutExpired``。

    子进程放在独立进程组里，超时时整组 SIGKILL，避免 ``communicate()`` 因后代
    进程仍持有管道而卡住。
    """
    script = next((part for part in argv if str(part).endswith(".py")), None)
    env = script_subprocess_env(extra_env, script_path=script)
    with subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=(os.name == "posix"),
    ) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout_sec)
        except BaseException:
            kill_process_group(child)
            raise
    return subprocess.CompletedProcess(argv, child.returncode, stdout, stderr)

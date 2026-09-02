# -*- coding: utf-8 -*-
"""
数据库连接配置。

配置优先级：
1. 环境变量（适用于 Docker / CI / systemd）
2. 项目根目录 .env 文件（适用于本地开发）
3. 代码内默认值（SQLite 回退，仅限开发环境）

MySQL (阿里云 RDS) 配置示例（.env 文件）：
    DB_TYPE=mysql
    DB_HOST=rm-xxxx.mysql.rds.aliyuncs.com
    DB_PORT=3306
    DB_NAME=fin-data
    DB_USER=fin_data
    DB_PASSWORD=your_password_here
    DB_CHARSET=utf8mb4

SQLite 回退配置（默认，无需任何配置）：
    DB_TYPE=sqlite
    DB_SQLITE_PATH=data/fin_data.db
"""

from __future__ import annotations

import os
from typing import Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_dotenv():
    """从 .env 文件加载环境变量（不覆盖已有变量）。"""
    env_file = os.path.join(_PROJECT_ROOT, ".env")
    if not os.path.isfile(env_file):
        return
    with open(env_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = value


_load_dotenv()

# ---------- 配置读取 ----------

DB_TYPE: str = os.environ.get("DB_TYPE", "sqlite").lower()

# MySQL
DB_HOST: str = os.environ.get("DB_HOST", "127.0.0.1")
DB_PORT: int = int(os.environ.get("DB_PORT", "3306"))
DB_NAME: str = os.environ.get("DB_NAME", "fin-data")
DB_USER: str = os.environ.get("DB_USER", "root")
DB_PASSWORD: str = os.environ.get("DB_PASSWORD", "")
DB_CHARSET: str = os.environ.get("DB_CHARSET", "utf8mb4")

# SQLite（回退）
DB_SQLITE_PATH: str = os.environ.get(
    "DB_SQLITE_PATH",
    os.path.join(_PROJECT_ROOT, "data", "fin_data.db"),
)

# crawl 双写新库（text.* / flow.*）。默认开；设 0/false/off 回退为只写老表。
# 不改 .env：未设置时视为 1。
_DUAL_RAW = (os.environ.get("FIN_DATA_DUAL_WRITE") or "1").strip().lower()
FIN_DATA_DUAL_WRITE: bool = _DUAL_RAW not in ("0", "false", "off", "no")

# crawl 旧表写入开关。默认停旧写新；设为 1/true 可回滚到旧表写入。
_LEGACY_RAW = (os.environ.get("FIN_DATA_LEGACY_WRITE") or "0").strip().lower()
FIN_DATA_LEGACY_WRITE: bool = _LEGACY_RAW not in ("0", "false", "off", "no")

# ---- 环境隔离硬闸（import 期即生效，覆盖 pytest/unittest/裸脚本全路径） ----
# 任何进程 import 本模块时：若 DB 目标是「远程主机 + 疑似生产库名」且未显式放行，
# 立即失败。生产由 systemd 注入 /etc/fin-data-prod.env（含 FIN_DATA_ALLOW_PROD_DB_NAME=1），
# 测试用内存 SQLite（DB_TYPE=sqlite）或本地测试库；两者都不会被误拦。
if DB_TYPE == "mysql":
    _db_host_l = (DB_HOST or "").strip().lower()
    _db_name_l = (DB_NAME or "").strip().lower()
    _is_test_name = "_test" in _db_name_l or _db_name_l.startswith("test_")
    _is_local_host = _db_host_l.startswith(("127.", "localhost", "::1"))
    _prod_like = _db_name_l in {"fin-data", "fin_data", "myfund"}
    _explicit_allow = os.getenv("FIN_DATA_ALLOW_PROD_DB_NAME") == "1"
    if _prod_like and not _is_test_name and not _explicit_allow and not _is_local_host:
        raise RuntimeError(
            f"拒绝启动：DB 目标 {DB_NAME!r}@{DB_HOST} 疑似生产库且未放行。"
            "生产请通过 /etc/fin-data-prod.env 注入并设 FIN_DATA_ALLOW_PROD_DB_NAME=1；"
            "测试库名应为 *_test 或 test_*。"
        )


def get_mysql_url() -> str:
    """返回 PyMySQL 连接 URL（用于诊断日志，密码脱敏）。"""
    return f"mysql+pymysql://{DB_USER}:***@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset={DB_CHARSET}"


def is_mysql() -> bool:
    return DB_TYPE == "mysql"


def require_mysql_production(script_name: str) -> None:
    """拒绝让生产同步脚本静默落到 SQLite 或非生产配置。"""
    if DB_TYPE != "mysql":
        raise RuntimeError(
            f"{script_name} 拒绝运行：DB_TYPE={DB_TYPE!r}，请先注入 /etc/fin-data-prod.env"
        )
    if os.environ.get("FIN_DATA_ALLOW_PROD_DB_NAME") != "1":
        raise RuntimeError(
            f"{script_name} 拒绝运行：缺少 FIN_DATA_ALLOW_PROD_DB_NAME=1；"
            "请通过 /etc/fin-data-prod.env 注入生产配置"
        )
    if not DB_HOST or not DB_NAME or not DB_USER or not DB_PASSWORD:
        raise RuntimeError(f"{script_name} 拒绝运行：生产 MySQL 配置不完整")

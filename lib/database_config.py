# -*- coding: utf-8 -*-
"""AOTH 数据库连接配置（白猪系统）。
通过 PyMySQL 连接阿里云 RDS MySQL 的 aoth 库。
复用 fin-data .env 中的 DB_HOST/DB_PORT/DB_USER/DB_PASSWORD。
"""

import os
import pymysql
import pymysql.cursors

# ---------- 配置加载 ----------
# 历史：本 lib 原在 /root/.config/opencode/scripts/lib/ 下，2026-05-08 随
# fin-data + dashboard 一同迁入 monorepo，路径推算改成"找同 repo 内
# services/fin_data/.env"。允许 AOTH_DB_ENV_FILE env 覆盖（独立 caller
# 可指向自带的 .env）。
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ENV_FILE = os.environ.get(
    "AOTH_DB_ENV_FILE",
    os.path.join(_REPO_ROOT, "services", "fin_data", ".env"),
)

def _load_dotenv(env_file):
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

_load_dotenv(_ENV_FILE)

DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_USER = os.environ.get("DB_USER", "root")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
DB_CHARSET = os.environ.get("DB_CHARSET", "utf8mb4")


class DatabaseConfig:
    """数据库配置类"""

    @staticmethod
    def get_config():
        return {
            "host": DB_HOST,
            "port": DB_PORT,
            "user": DB_USER,
            "password": DB_PASSWORD,
            "database": "aoth",
            "charset": DB_CHARSET,
        }


def create_mysql_connection():
    """创建 aoth 数据库连接"""
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database="aoth",
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
        connect_timeout=10,
        read_timeout=30,
        write_timeout=30,
    )


def get_table_info(table_name):
    """获取表结构信息"""
    conn = create_mysql_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY, "
            "COLUMN_DEFAULT, EXTRA, COLUMN_COMMENT "
            "FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = 'aoth' AND TABLE_NAME = %s "
            "ORDER BY ORDINAL_POSITION",
            (table_name,),
        )
        rows = cur.fetchall()
        cur.close()
        return rows
    finally:
        conn.close()


def test_database_connection():
    """测试数据库连接"""
    try:
        conn = create_mysql_connection()
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.close()
        conn.close()
        return True
    except Exception as e:
        print(f"数据库连接测试失败: {e}")
        return False

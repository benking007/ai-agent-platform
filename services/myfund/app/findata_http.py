"""fin-data HTTP 品牌前缀：默认 ``/api/v1/findata``，``/api/v1/tushare`` 为过渡别名。

fin-data #98 已把同一组 handler 双挂在两条前缀上。L5（myfund / tasksdk /
Skill）新默认写 findata；旧 tushare 路径在查找与校验时仍按同一端点解析。
不要匹配 ``/api/v1/tushare_finance``（旧信封，不是品牌前缀）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

FINDATA_API_PREFIX = "/api/v1/findata"
TUSHARE_API_PREFIX = "/api/v1/tushare"

_T = TypeVar("_T")


def _is_tushare_brand_path(path: str) -> bool:
    return path == TUSHARE_API_PREFIX or path.startswith(TUSHARE_API_PREFIX + "/")


def _is_findata_brand_path(path: str) -> bool:
    return path == FINDATA_API_PREFIX or path.startswith(FINDATA_API_PREFIX + "/")


def public_brand_path(path: str) -> str:
    """把 ``/api/v1/tushare/...`` 换成公共前缀；其它路径不变。"""
    if _is_tushare_brand_path(path):
        return FINDATA_API_PREFIX + path[len(TUSHARE_API_PREFIX) :]
    return path


def rewrite_branded_text(text: str) -> str:
    """把正文里的 ``/api/v1/tushare/`` 改成公共前缀；不碰 ``tushare_finance``。"""
    return text.replace(TUSHARE_API_PREFIX + "/", FINDATA_API_PREFIX + "/")


def branded_path_aliases(path: str) -> tuple[str, ...]:
    """一条 findata / tushare 路径对应的双前缀；其它路径原样返回。"""
    if _is_tushare_brand_path(path):
        return (path, FINDATA_API_PREFIX + path[len(TUSHARE_API_PREFIX) :])
    if _is_findata_brand_path(path):
        return (TUSHARE_API_PREFIX + path[len(FINDATA_API_PREFIX) :], path)
    return (path,)


def is_branded_fin_path(path: str) -> bool:
    return _is_tushare_brand_path(path) or _is_findata_brand_path(path)


def is_raw_fin_path(path: str) -> bool:
    return "/tushare/raw/" in path or "/findata/raw/" in path


def rewrite_path_map(paths: Mapping[str, _T]) -> dict[str, _T]:
    """把 map 的 tushare 键改写成 findata；双前缀同时出现时保留先见到的那条。"""
    out: dict[str, _T] = {}
    for key, value in paths.items():
        new_key = public_brand_path(key)
        if new_key in out:
            continue
        out[new_key] = value
    return out


def lookup_branded(table: Mapping[str, _T], path: str) -> _T | None:
    """按公共前缀或过渡别名查找；命中任一即返回。"""
    if path in table:
        return table[path]
    for alias in branded_path_aliases(path):
        if alias in table:
            return table[alias]
    return None

# -*- coding: utf-8 -*-
"""
龙头种子包：按主题打包的初始化脚本，便于按需 seed 入库。

每个种子模块需暴露：
- INDUSTRIES: list[dict]    行业列表（同 store.add_industry 参数）
- LEADERS:    list[dict]    龙头列表（同 store.add_leader 参数）
- DESCRIPTION: str          人类可读的主题简介

运行：
    python3 -m industry_leaders.cli seed-pack chip_semiconductor
"""

from importlib import import_module
from typing import Any


AVAILABLE_PACKS = [
    "chip_semiconductor",
    "ai_themes",
    "ai_devices",
    "robotics_automation",
    "biotech_pharma",
    "hk_biomed",
    "hk_cross_theme",
    "solar_pv",
    "ev_lithium_battery",
    "new_energy_equipment",
    "auto_intelligence",
    "cyclical_materials",
]


def load_pack(name: str) -> Any:
    if name not in AVAILABLE_PACKS:
        raise KeyError(f"unknown seed pack: {name} (available: {AVAILABLE_PACKS})")
    return import_module(f"industry_leaders.seeds.{name}")

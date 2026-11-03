"""Reviewed upstream methods. No user-controlled host, controller or identity fields."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re

LOWELL = "https://github.com/LowellLee/kpl/blob/master/KPL%E6%8E%A5%E5%8F%A3.md"
RAINY = "https://github.com/Rainynitesky/kaipanla-data-parser/blob/main/crawler_batch.py"
COMMON = {"PhoneOSNew": "1", "VerSion": "5.23.0.4", "apiv": "w44"}
# IDs are copied from live GetGPCPHBTS_Tag, never invented from sort codes.
TAG_NAMES = {"3": "最正宗", "16": "百日新高", "17": "人气激增", "20": "机构增仓",
             "8": "高股息", "7": "低PE", "66": "外资持股", "69": "机构预测",
             "19": "破净相关", "21": "研发费用", "9": "出海", "13": "三季报增长"}
RANKED_DATASETS = {"members", "institution_ranking", "tag_stocks"}
UNDATED_DATASETS = {"tags", "stock_plates"}
STOCK_DIRECT_DATASETS = {"stock_profile", "stock_plates"}


@dataclass(frozen=True)
class Dataset:
    key: str
    label: str
    host: str
    action: str
    controller: str
    method: str
    ttl: int
    source: str


DATASETS = {
    d.key: d for d in (
        Dataset("tags", "板块标签配置", "apphwshhq.longhuvip.com", "GetGPCPHBTS_Tag", "ZhiShuRanking", "GET", 86400, RAINY.replace("crawler_batch.py", "README.md")),
        Dataset("members", "板块最正宗排序", "apphis.longhuvip.com", "ZhiShuStockList_W8", "ZhiShuRanking", "GET", 86400, RAINY),
        Dataset("institution_ranking", "板块机构增仓排序", "apphis.longhuvip.com", "ZhiShuStockList_W8", "ZhiShuRanking", "GET", 86400, RAINY),
        Dataset("tag_stocks", "板块特色标签股票", "apphis.longhuvip.com", "ZhiShuStockList_W8", "ZhiShuRanking", "GET", 86400, RAINY),
        Dataset("auction", "个股竞价过程", "apphwhq.longhuvip.com", "GetStockBid", "StockL2Data", "GET", 86400, LOWELL),
        Dataset("stock_profile", "个股盘口与公开估值字段", "apphwhq.longhuvip.com", "GetStockPanKou", "StockL2Data", "GET", 86400, LOWELL),
        Dataset("stock_plates", "个股相关板块观察", "apphwshhq.longhuvip.com", "GetStockIDPlate", "StockL2Data", "GET", 86400, LOWELL),
        Dataset("dragon_tiger", "龙虎榜", "applhb.longhuvip.com", "GetStockList", "LongHuBang", "POST", 86400, LOWELL),
    )
}
PLANNED = [
    {"dataset": key, "label": label, "integration_status": "unavailable", "reason_code": "no_verified_anonymous_sample"}
    for key, label in (("tail_accumulation", "尾盘抢筹"), ("dragon_tiger_prediction", "龙虎榜预测"), ("theme_heat_full", "完整题材热度榜"), ("strongest_theme", "最强风口"))
]


def validate_scope(dataset: str, scope: str) -> str:
    if dataset not in DATASETS:
        raise ValueError("unknown_dataset")
    if dataset == "tag_stocks":
        if not isinstance(scope, str) or not re.fullmatch(r"8\d{5}:\d{1,2}", scope) or scope.split(":")[1] not in TAG_NAMES:
            raise ValueError("invalid_tag_scope")
        return scope
    pattern = r"8\d{5}" if dataset in {"tags", "members", "institution_ranking"} else r"\d{6}" if dataset == "auction" or dataset in STOCK_DIRECT_DATASETS else r"market"
    if not isinstance(scope, str) or not re.fullmatch(pattern, scope):
        raise ValueError("invalid_scope")
    return scope


def tag_scope(plate_id: str, tag_id: str) -> str:
    return validate_scope("tag_stocks", f"{plate_id}:{tag_id}")


def validate_date(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("invalid_date")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid_date") from None
    return value


def request_params(dataset: str, scope: str, requested_date: str | None, *, index: int = 0, page_size: int = 30, tag: dict | None = None) -> dict:
    validate_scope(dataset, scope)
    validate_date(requested_date)
    if type(index) is not int or not 0 <= index <= 30000 or index % 30:
        raise ValueError("invalid_page_index")
    if type(page_size) is not int or not 1 <= page_size <= 100:
        raise ValueError("invalid_page_size")
    spec = DATASETS[dataset]
    params = {**COMMON, "a": spec.action, "c": spec.controller}
    if dataset == "tags":
        params["PlateID"] = scope
    elif dataset in {"auction", "stock_profile"}:
        if dataset == "stock_profile" and requested_date is None:
            raise ValueError("date_required")
        params.update(VerSion="5.20.0.2", apiv="w41", StockID=scope)
    elif dataset == "stock_plates":
        # This response contains no date. A caller's analysis date is never
        # passed to the method or used to manufacture a dated snapshot.
        params.update(VerSion="5.22.0.2", apiv="w43", StockID=scope, Type="2")
    elif dataset == "dragon_tiger":
        if requested_date is None:
            raise ValueError("date_required")
        params.update(st="500", Time=requested_date, Index="0", Type="2")
    else:
        if requested_date is None:
            raise ValueError("date_required")
        expected = scope.split(":")[1] if dataset == "tag_stocks" else "20" if dataset == "institution_ranking" else "3"
        if not tag or str(tag.get("TSZB")) != expected or str(tag.get("IsOpen")) != "1":
            raise ValueError("tag_restricted")
        sort_type, order = str(tag.get("TSZB_Type", "")), str(tag.get("TSZB_Order", ""))
        if not re.fullmatch(r"\d{1,4}", sort_type) or order not in {"0", "1"}:
            raise ValueError("invalid_tag_config")
        params.update(PlateID=scope.split(":")[0], Date=requested_date, Type=sort_type, Order=order, st=str(page_size), Index=str(index), IsZZ="0")
        if dataset == "tag_stocks":
            # TSZB selects the tag pool. Type=6/TSZB_Type=0 is the documented
            # base ordering, verified for every open tag. Filed_Type=2 sort
            # codes cannot be placed in Type (it returns misleading empty data).
            params.update(Type="6", Order="1", TSZB=expected, TSZB_Type="0")
        elif dataset == "institution_ranking":
            # Same legacy sort scope, now includes header-aligned extensions.
            params.update(TSZB="20", TSZB_Type="0")
    return params

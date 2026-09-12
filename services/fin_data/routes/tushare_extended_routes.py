"""Tushare 全量参考缺口端点。

本模块只补齐现有 14 个领域路由没有覆盖的 Tushare 调用名。每个白名单项
都会注册成一条明确的 ``/api/v1/tushare/raw/<api_name>`` OpenAPI 路径，
处理逻辑仍复用 :mod:`clients.tushare_client_pool` 的单例、限速和 TTL 缓存。

为何使用静态白名单而不是任意 ``{api_name}`` 代理：

* 防止调用未审计或未来新增的上游方法；
* 保证 90 个接口名和文档 doc_id 一一对应、可做集合测试；
* 避免为形态一致的参数透传端点复制 90 份处理代码。

官方查询参数会透传给 Tushare SDK，同名重复参数按逗号拼接；认证、路由和
缓存层的保留参数会被过滤。组合保存和删除是有副作用的接口，只注册 POST，
支持 JSON object body，并额外要求管理密码。``pro_bar`` 是 tushare 顶层 SDK
helper，并非 ``pro_api`` 方法，保留明确的 501 降级端点，避免伪装成可由
客户端池调用的 Pro 接口。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

import clients.tushare_client_pool as _pool
from routes.cron_routes import require_admin_password
from routes.tushare.routes_util import df_to_records as _df_to_records

STATIC_TTL_S = 24 * 3600
REALTIME_TTL_S = 5

# These names belong to fin-data's authentication/routing/cache layers, not to
# Tushare. Filtering both query strings and JSON bodies prevents credentials
# leaking upstream and avoids duplicate keyword arguments to ``_pool.call``.
RESERVED_PARAMS = frozenset({"api_name", "token", "ttl"})

# p_save / p_delete mutate the upstream portfolio. Reuse the repository's
# existing management-level guard on top of the global token middleware.
_WRITE_AUTH = [Depends(require_admin_password)]


@dataclass(frozen=True, slots=True)
class EndpointSpec:
    api_name: str
    doc_id: int
    title: str
    category: str
    availability: str = "available"
    cache_ttl_s: int | None = None
    method: str = "GET"
    required_query: tuple[str, ...] = ()

    @property
    def path(self) -> str:
        return f"/api/v1/tushare/raw/{self.api_name}"


# 精确差集：243 个文档/API inventory 调用名 - 153 个现有调用名 = 90。
# availability:
#   available  常规 TS 直连；最终可用性仍取决于 token 积分/权限
#   permission 官方明确要求单独权限；失败时统一返回结构化 503
#   deprecated 官方标为停更；仍允许查询历史数据，并在响应中警告
#   sdk_only   非 pro_api 方法，不能走当前池，固定返回 501 + 替代建议
EXTENDED_ENDPOINTS: tuple[EndpointSpec, ...] = (
    EndpointSpec(
        "bak_basic",
        262,
        "股票历史列表",
        "股票数据 / 基础数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("bak_daily", 255, "备用行情", "股票数据 / 行情数据"),
    EndpointSpec("bond_blk", 271, "大宗交易", "债券专题"),
    EndpointSpec("bond_blk_detail", 272, "大宗交易明细", "债券专题"),
    EndpointSpec("broker_recommend", 267, "券商月度金股", "股票数据 / 特色数据"),
    EndpointSpec(
        "bse_mapping",
        375,
        "北交所新旧代码对照",
        "股票数据 / 基础数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("cb_rating", 458, "可转债债券评级", "债券专题"),
    EndpointSpec("cctv_news", 154, "新闻联播文字稿", "大模型语料"),
    EndpointSpec(
        "cn_cpi", 228, "居民消费价格指数（CPI）", "宏观经济 / 国内宏观 / 价格指数"
    ),
    EndpointSpec(
        "cn_ppi", 245, "工业生产者出厂价格指数（PPI）", "宏观经济 / 国内宏观 / 价格指数"
    ),
    EndpointSpec("cn_schedule", 461, "中国经济数据发布日程", "宏观经济 / 国内宏观"),
    EndpointSpec("daily_info", 215, "沪深市场每日交易统计", "指数专题"),
    EndpointSpec("dc_concept", 421, "题材数据（DC）", "股票数据 / 打板专题数据"),
    EndpointSpec("dc_concept_cons", 422, "题材成分（DC）", "股票数据 / 打板专题数据"),
    EndpointSpec("dc_hot", 321, "DC热榜", "股票数据 / 打板专题数据"),
    EndpointSpec(
        "dc_index",
        362,
        "DC概念板块分类",
        "股票数据 / 打板专题数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("dc_member", 363, "DC概念板块成分", "股票数据 / 打板专题数据"),
    EndpointSpec("eco_cal", 233, "全球财经事件", "债券专题"),
    EndpointSpec("etf_mins", 387, "ETF历史分钟", "ETF专题", "permission"),
    EndpointSpec(
        "etf_sh_cons",
        471,
        "每日篮子组合(沪市PCF）",
        "ETF专题",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec(
        "etf_sz_cons",
        472,
        "每日篮子组合(深市PCF）",
        "ETF专题",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec(
        "factor_list", 486, "因子列表", "量化因子库", "permission", STATIC_TTL_S
    ),
    EndpointSpec("factor_value", 490, "因子数据", "量化因子库", "permission"),
    EndpointSpec("ft_mins", 313, "历史分钟行情", "期货数据", "permission"),
    EndpointSpec("fut_index_daily", 468, "南华期货指数日线行情", "期货数据"),
    EndpointSpec(
        "fut_trade_cal", 467, "期货交易日历", "期货数据", "available", STATIC_TTL_S
    ),
    EndpointSpec(
        "hm_list",
        311,
        "市场游资最全名录",
        "股票数据 / 打板专题数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("idx_anns", 460, "指数公司公告", "ETF专题"),
    EndpointSpec("idx_mins", 419, "指数历史分钟", "指数专题", "permission"),
    EndpointSpec("irm_qa_sh", 366, "上证e互动问答", "大模型语料", "permission"),
    EndpointSpec("irm_qa_sz", 367, "深证易互动问答", "大模型语料", "permission"),
    EndpointSpec("kpl_concept_cons", 351, "题材成分（KP）", "股票数据 / 打板专题数据"),
    EndpointSpec("kpl_list", 347, "榜单数据（KP）", "股票数据 / 打板专题数据"),
    EndpointSpec("major_news", 195, "新闻通讯（长篇）", "大模型语料", "permission"),
    EndpointSpec("mkt_idx_bmk", 462, "基金业绩基准", "公募基金"),
    EndpointSpec("monetary_policy", 465, "央行货币政策执行报告", "大模型语料"),
    EndpointSpec("moneyflow", 170, "个股资金流向", "股票数据 / 资金流向数据"),
    EndpointSpec(
        "moneyflow_cnt_ths", 371, "板块资金流向（THS)", "股票数据 / 资金流向数据"
    ),
    EndpointSpec("moneyflow_dc", 349, "个股资金流向（DC）", "股票数据 / 资金流向数据"),
    EndpointSpec(
        "moneyflow_ind_dc", 344, "板块资金流向（DC）", "股票数据 / 资金流向数据"
    ),
    EndpointSpec(
        "moneyflow_ind_ths", 343, "行业资金流向（THS）", "股票数据 / 资金流向数据"
    ),
    EndpointSpec(
        "moneyflow_mkt_dc", 345, "大盘资金流向（DC）", "股票数据 / 资金流向数据"
    ),
    EndpointSpec(
        "moneyflow_ths", 348, "个股资金流向（THS）", "股票数据 / 资金流向数据"
    ),
    EndpointSpec("monthly", 145, "月线行情", "股票数据 / 行情数据"),
    EndpointSpec(
        "new_share",
        123,
        "IPO新股上市",
        "股票数据 / 基础数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("news", 143, "新闻快讯（短讯）", "大模型语料", "permission"),
    EndpointSpec("npr", 406, "国家政策库", "大模型语料"),
    EndpointSpec("p_delete", 447, "组合删除", "自选组合", cache_ttl_s=0, method="POST"),
    EndpointSpec(
        "p_get",
        449,
        "成分查询",
        "自选组合",
        required_query=("name",),
    ),
    EndpointSpec("p_list", 446, "组合列表", "自选组合"),
    EndpointSpec("p_save", 445, "组合保存", "自选组合", cache_ttl_s=0, method="POST"),
    EndpointSpec("pro_bar", 109, "通用行情接口", "股票数据 / 行情数据", "sdk_only"),
    EndpointSpec("report_rc", 292, "券商盈利预测数据", "股票数据 / 特色数据"),
    EndpointSpec("research_report", 415, "券商研究报告", "大模型语料", "permission"),
    EndpointSpec(
        "rt_etf_min", 416, "ETF实时分钟", "补充付费接口", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "rt_etf_min_daily",
        470,
        "ETF实时分钟-日累计",
        "补充付费接口",
        "permission",
        REALTIME_TTL_S,
    ),
    EndpointSpec(
        "rt_etf_sz_iopv", 454, "ETF实时参考", "ETF专题", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "rt_fut_min", 340, "实时分钟行情", "期货数据", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "rt_idx_min", 420, "指数实时分钟", "指数专题", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "rt_k", 372, "A股实时日线", "补充付费接口", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "rt_min", 374, "A股实时分钟", "补充付费接口", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "rt_min_daily",
        457,
        "A股实时分钟-日累计",
        "补充付费接口",
        "permission",
        REALTIME_TTL_S,
    ),
    EndpointSpec(
        "rt_sw_k", 417, "申万实时行情", "指数专题", "permission", REALTIME_TTL_S
    ),
    EndpointSpec(
        "slb_len_mm",
        334,
        "做市借券交易汇总(停）",
        "股票数据 / 两融及转融通",
        "deprecated",
    ),
    EndpointSpec(
        "slb_sec", 332, "转融券交易汇总(停）", "股票数据 / 两融及转融通", "deprecated"
    ),
    EndpointSpec(
        "slb_sec_detail",
        333,
        "转融券交易明细(停）",
        "股票数据 / 两融及转融通",
        "deprecated",
    ),
    EndpointSpec(
        "st", 423, "ST风险警示板股票", "股票数据 / 基础数据", "available", STATIC_TTL_S
    ),
    EndpointSpec(
        "stk_account", 164, "股票开户数据（停）", "股票数据 / 参考数据", "deprecated"
    ),
    EndpointSpec(
        "stk_account_old",
        165,
        "股票开户数据（旧）",
        "股票数据 / 参考数据",
        "deprecated",
    ),
    EndpointSpec("stk_ah_comparison", 399, "AH股比价", "股票数据 / 特色数据"),
    EndpointSpec("stk_alert", 453, "交易所重点提示证券", "股票数据 / 参考数据"),
    EndpointSpec(
        "stk_auction",
        369,
        "开盘竞价成交（当日）",
        "股票数据 / 打板专题数据",
        "available",
        REALTIME_TTL_S,
    ),
    EndpointSpec("stk_high_shock", 452, "个股严重异常波动", "股票数据 / 参考数据"),
    EndpointSpec("stk_holdertrade", 175, "股东增减持", "股票数据 / 参考数据"),
    EndpointSpec("stk_nineturn", 364, "神奇九转指标", "股票数据 / 特色数据"),
    EndpointSpec("stk_rewards", 194, "管理层薪酬和持股", "股票数据 / 基础数据"),
    EndpointSpec("stk_shock", 451, "个股异常波动", "股票数据 / 参考数据"),
    EndpointSpec("stk_surv", 275, "机构调研数据", "股票数据 / 特色数据"),
    EndpointSpec("sw_mins", 469, "SW历史分钟", "指数专题", "permission"),
    EndpointSpec("sz_daily_info", 268, "深圳市场每日交易情况", "指数专题"),
    EndpointSpec("tdx_daily", 378, "TDX概念板块行情", "股票数据 / 打板专题数据"),
    EndpointSpec(
        "tdx_index",
        376,
        "TDX概念板块分类",
        "股票数据 / 打板专题数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("tdx_member", 377, "TDX概念板块成分", "股票数据 / 打板专题数据"),
    EndpointSpec("ths_hot", 320, "THS热榜", "股票数据 / 打板专题数据"),
    EndpointSpec(
        "ths_index",
        259,
        "THS概念板块分类",
        "股票数据 / 打板专题数据",
        "available",
        STATIC_TTL_S,
    ),
    EndpointSpec("ths_member", 261, "THS概念板块成分", "股票数据 / 打板专题数据"),
    EndpointSpec("top10_cb_holders", 459, "可转债十大持有人", "债券专题"),
    EndpointSpec("top10_floatholders", 62, "前十大流通股东", "股票数据 / 参考数据"),
    EndpointSpec("top10_holders", 61, "前十大股东", "股票数据 / 参考数据"),
    EndpointSpec("weekly", 144, "周线行情", "股票数据 / 行情数据"),
)


router = APIRouter(prefix="/api/v1/tushare/raw", tags=["Tushare 全量透传"])


def _query_kwargs(request: Request) -> dict[str, Any]:
    """保留官方查询参数；重复 key 合并成 Tushare 常用逗号格式。"""
    kwargs: dict[str, Any] = {}
    for key in request.query_params:
        if key.lower() in RESERVED_PARAMS:
            continue
        values = [value for value in request.query_params.getlist(key) if value != ""]
        if values:
            kwargs[key] = values[0] if len(values) == 1 else ",".join(values)
    return kwargs


async def _request_kwargs(
    request: Request, spec: EndpointSpec
) -> dict[str, Any] | JSONResponse:
    kwargs = _query_kwargs(request)
    if spec.method != "POST":
        return kwargs

    body = await request.body()
    if not body:
        return kwargs
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - translate malformed user input to 400
        return JSONResponse(status_code=400, content={"error": "JSON body 格式错误"})
    if not isinstance(payload, dict):
        return JSONResponse(
            status_code=400, content={"error": "JSON body 必须是 object"}
        )
    payload = {
        key: value
        for key, value in payload.items()
        if key.lower() not in RESERVED_PARAMS
    }
    # Query string wins, making an override explicit in curl/debug sessions.
    return {**payload, **kwargs}


def _result_rows(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, dict):
        return [result]
    rows = _df_to_records(result)
    if all(isinstance(row, dict) for row in rows):
        return rows
    return [{"value": row} for row in rows]


def _description(spec: EndpointSpec) -> str:
    notes = {
        "available": "TS 直连；30 分钟默认缓存，静态接口 24 小时。",
        "permission": "TS 直连；官方明确要求单独权限，权限/频限错误降级为结构化 503。",
        "deprecated": "官方已停更；仅用于查询历史数据，响应包含 warning。",
        "sdk_only": "非 pro_api 方法；固定返回 501，并给出可用替代端点。",
    }
    description = (
        f"Tushare ``pro.{spec.api_name}``（doc_id={spec.doc_id}，{spec.category}）。"
        f"{notes[spec.availability]}官方参数通过 query string 透传；POST 另支持 JSON object。"
        "认证/路由保留参数 ``token``、``ttl``、``api_name`` 不会转发至上游。"
    )
    if spec.method == "POST":
        description += (
            "写操作端点：除全局授权 token 外，还必须提供 ``X-Admin-Password`` "
            "管理密码；共享只读 token 的部署应通过不配置管理密码保持禁用。"
        )
    if spec.required_query:
        names = " / ".join(spec.required_query)
        description += (
            f"本端点虽为 Tushare 原始透传，但 {names} 为真实必填；"
            "入口会显式校验，缺失时直接 400，不会把「必填参数」类错误丢给上游。"
        )
    return description


def _openapi_extra(spec: EndpointSpec) -> dict[str, Any] | None:
    if not spec.required_query:
        return None
    names = " / ".join(spec.required_query)
    return {
        "parameters": [
            {
                "name": name,
                "in": "query",
                "required": True,
                "schema": {"type": "string"},
                "description": (
                    f"Tushare ``pro.{spec.api_name}`` 必填参数。"
                    f"本端点透传上游，{names} 必须提供。"
                ),
            }
            for name in spec.required_query
        ]
    }


def _missing_required_query(spec: EndpointSpec, kwargs: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    for name in spec.required_query:
        value = kwargs.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(name)
    return missing


def _make_endpoint(spec: EndpointSpec):
    async def endpoint(request: Request):
        if spec.availability == "sdk_only":
            return JSONResponse(
                status_code=501,
                content={
                    "error": "pro_bar 是 tushare 顶层 SDK helper，不是 pro_api 方法，不能由统一客户端池转发",
                    "api": spec.api_name,
                    "source": "TS",
                    "availability": spec.availability,
                    "alternative": "/api/v1/tushare/stock/quote/factor-pro",
                },
            )

        kwargs = await _request_kwargs(request, spec)
        if isinstance(kwargs, JSONResponse):
            return kwargs
        missing = _missing_required_query(spec, kwargs)
        if missing:
            names = " / ".join(spec.required_query)
            return JSONResponse(
                status_code=400,
                content={
                    "error": "invalid_tushare_parameters",
                    "message": (
                        f"缺少必填参数：{', '.join(missing)}。"
                        f"Tushare pro.{spec.api_name} 要求提供 {names}"
                    ),
                    "api": spec.api_name,
                    "source": "TS",
                    "availability": spec.availability,
                },
            )
        try:
            if spec.cache_ttl_s is None:
                result = await asyncio.to_thread(_pool.call, spec.api_name, **kwargs)
            else:
                result = await asyncio.to_thread(
                    _pool.call, spec.api_name, ttl=spec.cache_ttl_s, **kwargs
                )
        except _pool.TushareSkillUnavailable as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "error": str(exc),
                    "api": spec.api_name,
                    "source": "TS",
                    "availability": spec.availability,
                },
            )
        except (TypeError, ValueError) as exc:
            return JSONResponse(
                status_code=400,
                content={
                    "error": "invalid_tushare_parameters",
                    "message": f"Tushare 请求参数无效：{exc}",
                    "api": spec.api_name,
                    "source": "TS",
                    "availability": spec.availability,
                },
            )
        except Exception as exc:  # noqa: BLE001 - normalize unexpected upstream errors
            return JSONResponse(
                status_code=503,
                content={
                    "error": "tushare_upstream_error",
                    "message": f"Tushare 上游调用失败：{exc}",
                    "api": spec.api_name,
                    "source": "TS",
                    "availability": spec.availability,
                },
            )

        rows = _result_rows(result)
        response: dict[str, Any] = {
            "api": spec.api_name,
            "source": "TS",
            "availability": spec.availability,
            "count": len(rows),
            "items": rows,
        }
        if spec.availability == "deprecated":
            response["warning"] = "该 Tushare 接口已停更，仅可能返回历史数据"
        return response

    endpoint.__name__ = f"tushare_raw_{spec.api_name}"
    endpoint.__doc__ = _description(spec)
    return endpoint


for _spec in EXTENDED_ENDPOINTS:
    router.add_api_route(
        f"/{_spec.api_name}",
        _make_endpoint(_spec),
        methods=[_spec.method],
        name=f"tushare_raw_{_spec.api_name}",
        summary=f"{_spec.title}（pro.{_spec.api_name}）",
        description=_description(_spec),
        dependencies=_WRITE_AUTH if _spec.method == "POST" else None,
        openapi_extra=_openapi_extra(_spec),
    )


__all__ = ["EXTENDED_ENDPOINTS", "RESERVED_PARAMS", "EndpointSpec", "router"]

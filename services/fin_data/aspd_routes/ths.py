"""ASPD routes — 同花顺机构一致预期 EPS。

数据源：basic.10jqka.com.cn/new/{code}/worth.html，GBK HTML，pandas.read_html 解析。
返回未来 1-3 年（年度 / 机构数 / 最小 / 均值 / 最大 / 行业平均）。
空数组合法（新股 / 偏门股没机构覆盖）。
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from clients.aspd_ths_client import ThsError, eps_forecast

from ._common import bad_code_response, first_valid_code, log, service_unavailable

router = APIRouter()


@router.get("/eps-forecast")
def aspd_eps_forecast(
    code: str | None = Query(None, description="A 股代码 6 位数字"),
    symbol: str | None = Query(None, description="code 的兼容别名"),
):
    """同花顺机构一致预期 EPS（按年度）。

    `eps_avg` 即一致预期 EPS。`n_institutions < 3` 时建议谨慎。
    空数组不算错——很多新股 / 偏门股没机构覆盖。
    """
    ok = first_valid_code(code, symbol)
    if not ok:
        return bad_code_response()
    code = ok
    try:
        rows = eps_forecast(code)
    except ThsError as e:
        log.warning(
            "aspd.eps_forecast.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return service_unavailable(str(e), source="ths.10jqka.worth", url=e.url)

    return {"code": code, "count": len(rows), "records": rows}

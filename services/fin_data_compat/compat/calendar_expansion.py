"""Reference calendar objects computed from a complete exchange-calendar snapshot."""
from bisect import bisect_left, bisect_right
from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, PrivateAttr

from .contracts import RequestModel, Row
from .errors import APIError


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def months_before(value, count):
    year, month = divmod(value.year * 12 + value.month - 1 - count, 12)
    return date(year, month + 1, min(value.day, monthrange(year, month + 1)[1]))


class DerivedRequest(RequestModel):
    tradeDate: date | None = None
    _as_of: date = PrivateAttr(default_factory=lambda: today())


class CycleRequest(RequestModel):
    cycle: Literal["M1", "M3", "M6", "Y1"]
    _as_of: date = PrivateAttr(default_factory=lambda: today())


class DerivedDates(Row):
    pubDate: str
    before1Day: str
    before2Day: str
    before3Day: str
    before4Day: str
    before1Week: str
    before2Week: str
    before1Month: str
    before2Month: str
    before3Month: str
    before6Month: str
    before1Year: str
    before2Year: str
    before3Year: str
    firstCtWeek: str
    lastCtWeek: str
    firstCtMonth: str
    lastCtMonth: str
    firstCtYear: str
    lastCtYear: str
    after1Day: str
    after2Day: str
    after3Day: str


class DerivedResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: DerivedDates


class DateListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[date]


OPERATIONS = [
    dict(id="get_trade_special_date", name="交易日历衍生", path="/trade-calender/special-date",
         upstream="findata", source_path="/calendar/window", mapper="calendar_derived",
         request=DerivedRequest, row=DerivedDates, method="GET", paginated=False,
         response_model=DerivedResponse, coverage="full",
         description="基于上海市场完整交易日历。tradeDate缺省为上海当日；非交易日先向前定位最近交易日。前N日/后N日为交易日，1/2周为前5/10个交易日；月/年按基准日回溯自然日期并向前定位交易日。范围包含端点；缺少覆盖返回50301。"),
    dict(id="get_cn_trade_calender_list", name="交易日历列表", path="/trade-calender/special-date/cn/list",
         upstream="findata", source_path="/calendar/window", mapper="calendar_cycle",
         request=CycleRequest, row=None, method="GET", paginated=False,
         response_model=DateListResponse, coverage="full",
         description="上海时区当日先定位最近交易日，再向前1/3/6/12个自然月，起点也向前定位最近交易日；包含两端，升序返回日期。月末不足日号时取月末；覆盖不足返回50301。"),
]


def source_params(op, request):
    if op.mapper == "calendar_cycle":
        end = request._as_of
        begin = months_before(end, {"M1": 1, "M3": 3, "M6": 6, "Y1": 12}[request.cycle]) - timedelta(days=31)
    elif op.mapper == "calendar_derived":
        end = request.tradeDate or request._as_of
        try:
            begin = months_before(end, 36) - timedelta(days=31)
            end = max(date(end.year, 12, 31), end + timedelta(days=31))
        except (ValueError, OverflowError) as exc:
            raise APIError(400, 40001, "日期超出交易日历可计算范围") from exc
    else:
        return None
    return {"start_date": begin.isoformat(), "end_date": end.isoformat(), "market": "SH"}


def _snapshot(op, request, body):
    params = source_params(op, request)
    start, end = date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"])
    if (not isinstance(body, dict) or body.get("source") != "core_trade_calendar"
            or not isinstance(body.get("items"), list) or type(body.get("total")) is not int
            or body["total"] != len(body["items"]) or body.get("page") != 1
            or body.get("page_size") != 1500 or len(body["items"]) > 1500):
        raise APIError(503, 50302, "交易日历返回不符合合同")
    values = {}
    try:
        for row in body["items"]:
            day = date.fromisoformat(str(row["trade_date"])[:10])
            flag = row["is_trade_day"]
            if (row.get("market") != "SH" or day in values or not start <= day <= end
                    or type(flag) not in {int, str, bool} or flag not in (0, 1, "0", "1", True, False)):
                raise ValueError("Invalid calendar row")
            values[day] = str(flag) in {"True", "1"}
    except (KeyError, TypeError, ValueError) as exc:
        raise APIError(503, 50302, "交易日历返回不符合合同") from exc
    if len(values) != (end - start).days + 1:
        raise APIError(503, 50301, "当前交易日历尚未覆盖查询范围")
    return sorted(day for day, is_open in values.items() if is_open)


def map_response(op, request, body):
    if op.mapper not in {"calendar_cycle", "calendar_derived"}:
        return None
    opened = _snapshot(op, request, body)
    if op.mapper == "calendar_cycle":
        if not opened:
            raise APIError(503, 50301, "当前交易日历尚未覆盖查询范围")
        boundary = months_before(opened[-1], {"M1": 1, "M3": 3, "M6": 6, "Y1": 12}[request.cycle])
        index = bisect_right(opened, boundary) - 1
        if index < 0:
            raise APIError(503, 50301, "当前交易日历尚未覆盖查询范围")
        return {"code": 0, "message": "ok", "data": [day.isoformat() for day in opened[index:]]}
    requested_base = request.tradeDate or request._as_of
    def prior(target):
        index = bisect_right(opened, target) - 1
        if index < 0:
            raise APIError(503, 50301, "当前交易日历尚未覆盖查询范围")
        return opened[index]
    def edges(begin, end):
        days = opened[bisect_left(opened, begin):bisect_right(opened, end)]
        if not days:
            raise APIError(503, 50301, "当前交易日历尚未覆盖查询范围")
        return days[0], days[-1]
    base = prior(requested_base)
    before = opened[:bisect_left(opened, base)]
    after = opened[bisect_right(opened, base):]
    if len(before) < 10 or len(after) < 3:
        raise APIError(503, 50301, "当前交易日历尚未覆盖查询范围")
    values = {"pubDate": base}
    values.update({f"before{n}Day": before[-n] for n in range(1, 5)})
    values.update({f"after{n}Day": after[n-1] for n in range(1, 4)})
    values.update({f"before{n}Week": before[-n*5] for n in (1, 2)})
    values.update({f"before{n}Month": prior(months_before(base, n)) for n in (1, 2, 3, 6)})
    values.update({f"before{n}Year": prior(months_before(base, n * 12)) for n in (1, 2, 3)})
    week_start = base - timedelta(days=base.weekday())
    for label, begin, end in (
        ("Week", week_start, week_start + timedelta(days=6)),
        ("Month", base.replace(day=1), base.replace(day=monthrange(base.year, base.month)[1])),
        ("Year", date(base.year, 1, 1), date(base.year, 12, 31)),
    ):
        values["firstCt"+label], values["lastCt"+label] = edges(begin, end)
    return {"code": 0, "message": "ok", "data": {key: value.isoformat()+" 00:00:00" for key, value in values.items()}}

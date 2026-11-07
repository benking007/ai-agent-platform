"""Operator-controlled access levels and integer quota units; no invented pricing."""
import json
import re

from .errors import APIError

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS principal_policies (
        principal_id VARCHAR(64) PRIMARY KEY, max_level INTEGER NOT NULL,
        daily_units INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS key_policies (
        key_id VARCHAR(64) PRIMARY KEY, scopes_json TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS operation_policies (
        reference_id VARCHAR(20) PRIMARY KEY, units INTEGER NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS request_costs (
        request_id VARCHAR(64) PRIMARY KEY, units INTEGER NOT NULL,
        reference_id VARCHAR(20) NOT NULL)""",
]


def admission(conn, principal, key, day, reference_id, level, default_units, *, no_additional_charge=False):
    policy = conn.execute("SELECT max_level,daily_units FROM principal_policies WHERE principal_id=?",
                          (principal["id"],)).fetchone()
    # Public beta retains the existing default access, without manufacturing a
    # paid tier. Operators can grant narrower access and assign integer units.
    max_level, limit = (policy["max_level"], policy["daily_units"]) if policy else (5, principal["daily_limit"])
    if int(level) > max_level:
        raise APIError(403,40301,"当前账号未开通此数据权限")
    scope = conn.execute("SELECT scopes_json FROM key_policies WHERE key_id=?",(key["id"],)).fetchone()
    if scope:
        try:
            scopes=json.loads(scope["scopes_json"])
            if (not isinstance(scopes,list) or len(scopes)>318
                    or any(not isinstance(item,str) or not re.fullmatch(r"api-[0-9]{3}",item)
                           or not 1<=int(item[4:])<=318 for item in scopes)
                    or len(scopes)!=len(set(scopes))):
                raise ValueError("invalid explicit scope list")
        except (ValueError,TypeError) as exc:
            # Object keys and string substrings must never grant permissions.
            raise APIError(503,50302,"数据权限配置暂不可用") from exc
        if reference_id not in scopes:
            raise APIError(403,40301,"此 apiKey 未获准调用该接口")
    op = conn.execute("SELECT units,enabled FROM operation_policies WHERE reference_id=?",(reference_id,)).fetchone()
    units = 0 if no_additional_charge else op["units"] if op else default_units
    if not isinstance(units,int) or not (0 if no_additional_charge else 1)<=units<=100000 or not 1<=max_level<=5 or limit<1:
        raise APIError(503,50302,"数据额度配置暂不可用")
    if op and not op["enabled"]:
        raise APIError(403,40301,"此数据产品暂未开放")
    row = conn.execute("""SELECT COALESCE(SUM(COALESCE(c.units,1)),0) AS used
        FROM api_requests r LEFT JOIN request_costs c ON c.request_id=r.id
        WHERE r.principal_id=? AND r.request_day=? AND r.status IN ('pending','succeeded')""",
        (principal["id"],day)).fetchone()
    if row["used"] + units > limit:
        raise APIError(429,42902,"今日数据额度已用完")
    return units


def usage(conn, principal, day):
    policy=conn.execute("SELECT max_level,daily_units FROM principal_policies WHERE principal_id=?",(principal["id"],)).fetchone()
    rows=conn.execute("""SELECT r.status,COALESCE(SUM(COALESCE(c.units,1)),0) AS units
        FROM api_requests r LEFT JOIN request_costs c ON c.request_id=r.id
        WHERE r.principal_id=? AND r.request_day=? GROUP BY r.status""",(principal["id"],day)).fetchall()
    values={r["status"]:r["units"] for r in rows}
    limit=policy["daily_units"] if policy else principal["daily_limit"]
    used,reserved=values.get("succeeded",0),values.get("pending",0)
    return dict(max_level=policy["max_level"] if policy else 5,daily_units=limit,used_units=used,
                reserved_units=reserved,remaining_units=max(0,limit-used-reserved),unit_description="数据调用额度；不是货币价格")

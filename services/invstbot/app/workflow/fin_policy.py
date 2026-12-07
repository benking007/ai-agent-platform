"""data_api 节点对 fin-data 的请求策略与路径模板绑定（ADR-0002）。

策略参数（前缀、拒绝段、POST 白名单、段正则、模板段正则、可推断参数名）来自契约
``contracts/workflow-node-contract.json`` 的 ``data_api`` 节；前端
``apps/myfund-web/src/lib/finRequestPolicy.js`` 由同一份 JSON 派生同构判定，因此
「前端目录里能选的」与「运行期能跑的」是同一个集合。两端以 ``violation code`` 对齐，
中文文案只在后端一处。

模板路径（``/api/v1/kline/stock/{code}``）不再一律拒绝：``bind_fin_path_template`` 用
节点 ``params`` 的同名值替换模板段、并把用掉的名字从查询参数里剔除；绑定后的具体
路径再过 ``fin_request_policy_violation``，所以拒绝段 / POST 白名单对绑定值同样生效。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import contract as _contract

PATH_PREFIX: str = _contract.FIN_PATH_PREFIX
DENY_SEGMENTS = _contract.FIN_DENY_SEGMENTS
POST_ALLOW_EXACT = _contract.FIN_POST_ALLOW_EXACT
POST_ALLOW_PREFIXES: tuple[str, ...] = _contract.FIN_POST_ALLOW_PREFIXES
SECURITY_PARAM_NAMES = _contract.FIN_SECURITY_PARAM_NAMES
DATE_PARAM_NAMES = _contract.FIN_DATE_PARAM_NAMES
SEGMENT_RE = re.compile(_contract.FIN_PATH_SEGMENT_PATTERN)
PATH_PARAM_RE = re.compile(_contract.FIN_PATH_PARAM_PATTERN)
# 运维可用逗号分隔路径临时放行新增的查询型 POST；长期应写入契约 post_allow_exact。
POST_ALLOW_ENV = "MYFUND_WORKFLOW_FIN_POST_ALLOW"

VIOLATION_MESSAGES: dict[str, str] = {
    "prefix": f"仅允许 {PATH_PREFIX} 下的数据接口",
    "traversal": "路径含穿越或非法字符",
    "template": "模板参数未替换",
    "segment": "路径段非法",
    "normalize": "路径归一化后不一致",
    "deny": "运维/调度类路径不属于数据接口",
    "post": "该 POST 端点不在查询型白名单",
}
VIOLATION_CODES = frozenset(VIOLATION_MESSAGES)
# 路径模板绑定阶段的失败码（不是策略拒绝，而是节点参数缺失/非法）。
BIND_MISSING = "path_param_missing"
BIND_INVALID = "path_param_invalid"


def fin_path_has_traversal(path: str) -> bool:
    """保存期即拒绝的形状：目录里任何合法端点都不含这些字符。"""
    text = str(path or "")
    return (
        ".." in text
        or "//" in text[1:]
        or any(ch.isspace() for ch in text)
        or "?" in text
        or "#" in text
    )


def extra_post_allow() -> frozenset[str]:
    raw = os.getenv(POST_ALLOW_ENV, "")
    return frozenset(
        item.strip() for item in raw.split(",") if item.strip().startswith("/")
    )


def fin_request_policy_violation(path: str, method: str = "GET") -> str | None:
    """返回违规码（``VIOLATION_CODES`` 之一）；通过返回 None。

    GET：``path_prefix`` 下任意数据面路径（段级校验 + 归一化一致 + 排除运维族）。
    POST：仅查询型白名单。这样既不影响目录里 400+ 个只读接口，也堵住
    ``/api/../`` 归一化绕过与 cron/admin/纸面交易等写操作。
    """
    text = str(path or "").strip()
    # 已核对的开放库只读路径不在 /api/v1/ 下。POST 和未核对的 /v1 路径仍然拒绝。
    from .open_reads import is_open_workflow_path

    if is_open_workflow_path(text):
        if str(method or "GET").upper() != "GET":
            return "post"
        return None
    if not text.startswith(PATH_PREFIX):
        return "prefix"
    if fin_path_has_traversal(text):
        return "traversal"
    if "{" in text or "}" in text:
        return "template"
    segments = text[1:].split("/")
    if any(not SEGMENT_RE.fullmatch(seg) for seg in segments):
        return "segment"
    if httpx.URL(f"http://fin-data{text}").path != text:
        return "normalize"
    if DENY_SEGMENTS.intersection(segments):
        return "deny"
    if str(method or "GET").upper() == "POST" and not (
        text in POST_ALLOW_EXACT
        or text.startswith(POST_ALLOW_PREFIXES)
        or text in extra_post_allow()
    ):
        return "post"
    return None


def fin_request_policy_error(path: str, method: str = "GET") -> str | None:
    """``fin_request_policy_violation`` 的中文文案版本；通过返回 None。"""
    code = fin_request_policy_violation(path, method)
    return None if code is None else VIOLATION_MESSAGES[code]


def path_template_params(path: str) -> tuple[str, ...]:
    """按出现顺序返回模板段参数名；含无法识别的 ``{`` 形状时返回空元组（不可绑定）。"""
    text = str(path or "")
    if "{" not in text and "}" not in text:
        return ()
    names: list[str] = []
    for segment in text.split("/"):
        if "{" not in segment and "}" not in segment:
            continue
        match = PATH_PARAM_RE.fullmatch(segment)
        if match is None:
            return ()
        names.append(match.group(1))
    return tuple(names)


def fin_request_runnable_violation(path: str, method: str = "GET") -> str | None:
    """「可运行面」判定：具体路径直接过策略；可绑定的模板按占位值探测。

    前端目录用这一判定决定条目是否可选：模板段全部是整段 ``{name}`` /
    ``{name:conv}`` 形状、且用合法占位值替换后能通过策略（前缀 / 拒绝段 / POST
    白名单都对占位路径生效）的条目视为可运行——运行期由节点参数或推断补齐实参。
    """
    text = str(path or "").strip()
    names = path_template_params(text)
    if not names:
        return fin_request_policy_violation(text, method)
    probe = _substitute(text, {name: "x" for name in names})
    return fin_request_policy_violation(probe, method)


def _substitute(path: str, values: dict[str, str]) -> str:
    out: list[str] = []
    for segment in path.split("/"):
        match = PATH_PARAM_RE.fullmatch(segment) if "{" in segment else None
        out.append(values[match.group(1)] if match else segment)
    return "/".join(out)


_MISSING = object()


def _slot_text(value: Any) -> str | object:
    """标量 → 文本；None/空白 → ``_MISSING``；布尔/容器等不可入路径的值 → 空串（非法）。"""
    if value is None:
        return _MISSING
    if isinstance(value, str):
        return value.strip() or _MISSING
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return ""


@dataclass(frozen=True)
class BoundPath:
    """路径模板绑定结果。``path`` 为空表示未能绑定（见 ``missing`` / ``invalid``）。"""

    path: str
    template: str
    bound: dict[str, str] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    invalid: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return bool(self.path)


def bind_fin_path_template(path: str, params: dict[str, Any] | None) -> BoundPath:
    """把 ``{name}`` 模板段替换为 ``params[name]``；值必须是合法路径段。

    - 非模板路径原样返回（``bound`` 为空）。
    - 缺值 → ``missing``；值非标量或替换后不是合法路径段 → ``invalid``。
    - 绑定成功后调用方仍须对 ``path`` 做 ``fin_request_policy_violation``。
    """
    template = str(path or "").strip()
    names = path_template_params(template)
    if not names:
        return BoundPath(path=template, template=template)
    source = params if isinstance(params, dict) else {}
    bound: dict[str, str] = {}
    missing: list[str] = []
    invalid: list[str] = []
    for name in names:
        text = _slot_text(source.get(name))
        if text is _MISSING:
            missing.append(name)
        elif not isinstance(text, str) or not SEGMENT_RE.fullmatch(text):
            invalid.append(name)
        else:
            bound[name] = text
    if missing or invalid:
        return BoundPath(
            path="",
            template=template,
            bound=bound,
            missing=tuple(missing),
            invalid=tuple(invalid),
        )
    return BoundPath(path=_substitute(template, bound), template=template, bound=bound)


def query_params_without_bound(
    params: dict[str, Any], bound: dict[str, str]
) -> dict[str, Any]:
    """绑定进路径的参数不再重复出现在查询串 / 请求体里。"""
    if not bound:
        return dict(params)
    return {key: value for key, value in params.items() if key not in bound}

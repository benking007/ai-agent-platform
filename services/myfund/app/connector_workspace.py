# -*- coding: utf-8 -*-
"""用户文件和持仓台账。只碰当前用户的上传目录，不接收外部凭证。

输出只写到 ``uploads/<user_id>/connector-output/``。台账写回的文件名必须包含「测试」。
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

from . import config
from .connector_oauth import ConnectorError
from .uploads import ensure_upload_dir, resolve_upload_path

_TEXT_EXTS = frozenset({"txt", "md", "csv", "tsv", "json"})
_OUTPUT_EXTS = frozenset({"txt", "md", "csv", "json"})
_READ_LIMIT = 8000
_WRITE_LIMIT = 100_000
_MAX_ROWS = 500
_NAME_KEYS = {"名称", "name", "标的", "资产", "asset"}
_CLASS_KEYS = {"类别", "asset_class", "资产类别", "分类", "class"}
_VALUE_KEYS = {"市值", "market_value", "金额", "value", "市值元"}
_QTY_KEYS = {"数量", "quantity", "股数", "份额"}
_COST_KEYS = {"成本", "cost", "成本价"}
_TOTAL_NAMES = {"合计", "总计", "total", "合计市值"}


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "local": True,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }


def file_tools() -> list[dict]:
    return [
        _tool(
            "list_files",
            "只读。列出当前账号上传的文件和连接器输出区里的文件。",
            {},
            [],
        ),
        _tool(
            "read_file",
            "只读。按上传 id 读取文本。PDF、Word、Excel、PPT 请用文档解析。",
            {"file_id": {"type": "string", "description": "上传 id，32 位十六进制"}},
            ["file_id"],
        ),
        _tool(
            "write_output",
            "把文本写到当前账号的输出区。不能写到上传目录以外，也不会改别人的文件。",
            {
                "filename": {"type": "string", "description": "txt、md、csv 或 json"},
                "text": {"type": "string"},
            },
            ["filename", "text"],
        ),
    ]


def ledger_tools() -> list[dict]:
    return [
        _tool(
            "summarize_ledger",
            "只读。读取 CSV 或 Excel 台账，核对资产分布和合计。不拉行情。",
            {"file_id": {"type": "string"}},
            ["file_id"],
        ),
        _tool(
            "write_test_ledger",
            "把 CSV 写到输出区。文件名必须包含「测试」，其它名字会拒绝。",
            {
                "filename": {"type": "string"},
                "csv_text": {"type": "string"},
            },
            ["filename", "csv_text"],
        ),
    ]


def invoke(slug: str, name: str, arguments: dict | None, user_id: int) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    if slug == "files":
        return _files(name, args, int(user_id))
    if slug == "ledger":
        return _ledger(name, args, int(user_id))
    raise ConnectorError("这个工具不能调用", status_code=400)


def _files(name: str, args: dict, user_id: int) -> str:
    if name == "list_files":
        return _list_files(user_id)
    if name == "read_file":
        return _read_text(user_id, str(args.get("file_id") or ""))
    if name == "write_output":
        return _write_output(
            user_id,
            str(args.get("filename") or ""),
            str(args.get("text") if args.get("text") is not None else ""),
            exts=_OUTPUT_EXTS,
        )
    raise ConnectorError("这个工具不能调用", status_code=400)


def _ledger(name: str, args: dict, user_id: int) -> str:
    if name == "summarize_ledger":
        return _summarize(user_id, str(args.get("file_id") or ""))
    if name == "write_test_ledger":
        filename = str(args.get("filename") or "")
        if "测试" not in filename:
            raise ConnectorError("只允许写名称包含「测试」的台账文件。", status_code=400)
        return _write_output(
            user_id,
            filename,
            str(args.get("csv_text") if args.get("csv_text") is not None else ""),
            exts=frozenset({"csv"}),
        )
    raise ConnectorError("这个工具不能调用", status_code=400)


def _user_dir(user_id: int) -> Path:
    root = ensure_upload_dir()
    dest = (root / str(int(user_id))).resolve()
    try:
        dest.relative_to(root)
    except ValueError as exc:
        raise ConnectorError("找不到当前账号的文件目录。", status_code=400) from exc
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def _output_dir(user_id: int) -> Path:
    dest = (_user_dir(user_id) / "connector-output").resolve()
    try:
        dest.relative_to(_user_dir(user_id))
    except ValueError as exc:
        raise ConnectorError("输出目录不可用。", status_code=400) from exc
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def _list_files(user_id: int) -> str:
    folder = _user_dir(user_id)
    uploads: list[str] = []
    for path in sorted(folder.iterdir(), key=lambda item: item.name):
        if not path.is_file() or path.name.startswith(".") or path.name.startswith("avatar."):
            continue
        uploads.append(f"{path.stem}  {path.name}  {path.stat().st_size}字节")
    outputs: list[str] = []
    out = folder / "connector-output"
    if out.is_dir():
        for path in sorted(out.iterdir(), key=lambda item: item.name):
            if path.is_file() and not path.name.startswith("."):
                outputs.append(f"out/{path.name}  {path.stat().st_size}字节")
    if not uploads and not outputs:
        return "当前账号还没有上传文件，输出区也是空的。"
    lines = ["上传文件："]
    lines.extend(uploads or ["（无）"])
    lines.append("输出区：")
    lines.extend(outputs or ["（无）"])
    return "\n".join(lines)[:_READ_LIMIT]


def _read_text(user_id: int, file_id: str) -> str:
    path = _owned_file(user_id, file_id)
    ext = path.suffix.lower().lstrip(".")
    if ext not in _TEXT_EXTS:
        raise ConnectorError("这个文件不是文本。PDF、Word、Excel、PPT 请用文档解析。", status_code=400)
    data = path.read_bytes()
    if b"\x00" in data[:512]:
        raise ConnectorError("这个文件不是文本。", status_code=400)
    text = data.decode("utf-8", errors="replace")
    if len(text) > _READ_LIMIT:
        return text[:_READ_LIMIT] + "\n…正文已截断"
    return text or "文件是空的。"


def _owned_file(user_id: int, file_id: str) -> Path:
    raw = (file_id or "").strip()
    if raw.startswith("out/"):
        name = _safe_name(raw[4:], _OUTPUT_EXTS | _TEXT_EXTS)
        path = (_output_dir(user_id) / name).resolve()
        try:
            path.relative_to(_output_dir(user_id))
        except ValueError as exc:
            raise ConnectorError("找不到这个文件。", status_code=404) from exc
        if not path.is_file():
            raise ConnectorError("找不到这个文件。", status_code=404)
        return path
    path = resolve_upload_path(raw, int(user_id))
    if path is None or not path.is_file():
        raise ConnectorError("找不到这个文件。", status_code=404)
    root = Path(config.UPLOAD_DIR).resolve()
    try:
        path.resolve().relative_to(_user_dir(user_id))
        _user_dir(user_id).relative_to(root)
    except ValueError as exc:
        raise ConnectorError("找不到这个文件。", status_code=404) from exc
    return path


def _safe_name(filename: str, exts: frozenset[str]) -> str:
    raw = (filename or "").strip()
    if not raw or "/" in raw or "\\" in raw or raw.startswith(".") or ".." in raw:
        raise ConnectorError("文件名不合法。", status_code=400)
    if Path(raw).name != raw:
        raise ConnectorError("文件名不合法。", status_code=400)
    ext = Path(raw).suffix.lower().lstrip(".")
    if ext not in exts:
        allowed = "、".join(sorted(exts))
        raise ConnectorError(f"只允许写入 {allowed}。", status_code=400)
    if len(raw) > 80:
        raise ConnectorError("文件名过长。", status_code=400)
    return raw


def _write_output(user_id: int, filename: str, text: str, *, exts: frozenset[str]) -> str:
    name = _safe_name(filename, exts)
    if len(text.encode("utf-8")) > _WRITE_LIMIT:
        raise ConnectorError("内容超过 100KB，没有写入。", status_code=400)
    dest = (_output_dir(user_id) / name).resolve()
    try:
        dest.relative_to(_output_dir(user_id))
    except ValueError as exc:
        raise ConnectorError("文件名不合法。", status_code=400) from exc
    dest.write_text(text, encoding="utf-8")
    return f"已写入输出区 {name}，{dest.stat().st_size} 字节。没有改上传目录以外的文件。"


def _summarize(user_id: int, file_id: str) -> str:
    path = _owned_file(user_id, file_id)
    ext = path.suffix.lower().lstrip(".")
    if ext == "csv":
        rows = _read_csv(path)
    elif ext == "xlsx":
        rows = _read_xlsx(path)
    else:
        raise ConnectorError("台账只读 CSV 或 xlsx。", status_code=400)
    if not rows:
        raise ConnectorError("台账是空的。", status_code=400)
    headers = [_norm_header(cell) for cell in rows[0]]
    name_at = _find(headers, _NAME_KEYS)
    class_at = _find(headers, _CLASS_KEYS)
    value_at = _find(headers, _VALUE_KEYS)
    qty_at = _find(headers, _QTY_KEYS)
    cost_at = _find(headers, _COST_KEYS)
    if value_at is None and (qty_at is None or cost_at is None):
        raise ConnectorError("台账需要「市值」列，或者同时有「数量」和「成本」。", status_code=400)
    groups: dict[str, float] = {}
    counted = 0
    skipped = 0
    declared: float | None = None
    for raw in rows[1:_MAX_ROWS + 1]:
        name = _cell(raw, name_at)
        if name.strip().lower() in _TOTAL_NAMES or name.strip() in _TOTAL_NAMES:
            declared = _number(_cell(raw, value_at))
            continue
        value = _number(_cell(raw, value_at))
        if value is None and qty_at is not None and cost_at is not None:
            qty = _number(_cell(raw, qty_at))
            cost = _number(_cell(raw, cost_at))
            if qty is not None and cost is not None:
                value = qty * cost
        if value is None:
            skipped += 1
            continue
        label = _cell(raw, class_at).strip() or "未分类"
        groups[label] = groups.get(label, 0.0) + value
        counted += 1
    if counted == 0:
        raise ConnectorError("没有可以合计的数据行。", status_code=400)
    total = sum(groups.values())
    lines = [f"台账合计 { _fmt(total) }，共 {counted} 行。"]
    if skipped:
        lines.append(f"跳过 {skipped} 行，因为没有市值。")
    lines.append("资产分布：")
    for label, value in sorted(groups.items(), key=lambda item: (-item[1], item[0])):
        pct = (value / total * 100) if total else 0
        lines.append(f"- {label}  {_fmt(value)}  {pct:.2f}%")
    grouped = sum(groups.values())
    lines.append(f"分类加总 {_fmt(grouped)}，与明细合计差额 {_fmt(grouped - total)}。")
    if declared is None:
        lines.append("文件里没有「合计」行，以上合计来自明细加总。")
    else:
        diff = total - declared
        verdict = "一致" if abs(diff) < 0.01 else "不一致"
        lines.append(f"文件合计 {_fmt(declared)}，与明细 {verdict}，差额 {_fmt(diff)}。")
    lines.append("这是台账自核，不是行情。")
    return "\n".join(lines)


def _read_csv(path: Path) -> list[list[str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    return [row for _, row in zip(range(_MAX_ROWS + 1), reader)]


def _read_xlsx(path: Path) -> list[list[str]]:
    try:
        import openpyxl
    except ImportError as exc:
        raise ConnectorError("当前环境读不了 Excel。", status_code=500) from exc
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        sheet = workbook.worksheets[0]
        rows: list[list[str]] = []
        for index, row in enumerate(sheet.iter_rows(max_row=_MAX_ROWS + 1, max_col=12, values_only=True)):
            if index > _MAX_ROWS:
                break
            rows.append(["" if cell is None else str(cell) for cell in row])
        return rows
    finally:
        workbook.close()


def _norm_header(value: str) -> str:
    return str(value or "").strip().lower().replace(" ", "")


def _find(headers: list[str], names: set[str]) -> int | None:
    wanted = {item.lower() for item in names}
    for index, header in enumerate(headers):
        if header in wanted:
            return index
    return None


def _cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return str(row[index] or "")


def _number(value: str) -> float | None:
    text = str(value or "").strip().replace(",", "").replace("，", "").replace("元", "").replace(" ", "")
    if not text or text in {"-", "—"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _fmt(value: float) -> str:
    return f"{value:.2f}"

#!/usr/bin/env python3
"""Import the complete user-supplied API reference without losing its hierarchy."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import html
import json
from pathlib import Path
import re


def clean(value):
    return html.unescape(re.sub(r"<br\s*/?>", "\n", value.strip(), flags=re.I)).replace(r"\|", "|")


def tables(section):
    result, current = [], []
    for line in section.splitlines():
        if line.startswith("|"):
            cells = [clean(cell) for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            if all(re.fullmatch(r":?-+:?", cell.replace(" ", "")) for cell in cells):
                continue
            current.append(cells)
        elif current:
            result.append(current)
            current = []
    if current:
        result.append(current)
    return result


def between(text, start, end):
    if start not in text:
        return ""
    result = text.split(start, 1)[1]
    return result.split(end, 1)[0] if end in result else result


def field_schema(field):
    raw = field["type"]
    if raw.endswith("[]"):
        schema = {"type": "array", "items": field_schema({**field, "type": raw[:-2]})}
    else:
        match = re.fullmatch(r"(enum|integer|number|string|boolean|object|array)(?:<([^>]+)>)?", raw)
        if not match:
            return {"description": field["description"], "x-reference-type": raw}
        type_name, format_name = match.groups()
        if type_name == "enum":
            type_name, format_name = format_name or "string", None
        schema = {"type": type_name}
        if format_name:
            schema["format"] = format_name
    if field["description"] not in {"—", "文档未说明", ""}:
        schema["description"] = field["description"]
    rules = field.get("constraints", "")
    enums = re.search(r"(?:枚举[:：]\s*)?(\[.*\])", field.get("enum", "") or rules, re.S)
    if enums:
        try:
            schema["enum"] = json.loads(enums[1])
        except ValueError:
            schema["x-reference-enum"] = enums[1]
    return schema


def expanded_schema(fields):
    root = {}
    for field in fields:
        if field["path"] == "$":
            root.update(field_schema(field))
            continue
        tokens = re.findall(r"[^.\[\]]+|\[\]", field["path"])
        node = root
        parent, name = None, None
        for token in tokens:
            parent, name = node, token
            if token == "[]":
                node["type"] = "array"
                node = node.setdefault("items", {})
            else:
                node["type"] = "object"
                node = node.setdefault("properties", {}).setdefault(token, {})
        node.update(field_schema(field))
        if field["required"] == "是" and parent is not None and name != "[]":
            required = parent.setdefault("required", [])
            if name not in required:
                required.append(name)
    return root


def table_fields(table):
    rows = []
    for row in table[1:]:
        if len(row) < 6:
            raise ValueError("Incomplete field table row")
        rows.append(dict(path=row[0], type=row[1], required=row[2], description=row[3],
                         constraints=row[4], example=row[5]))
    return rows


def semantic_warnings(record):
    """Keep ambiguous source definitions intact and explain them separately."""
    warnings = []
    for field in record['requestFields'] + record['responseFields']:
        enums = field_schema(field).get('enum', [])
        encoded = [json.dumps(value, sort_keys=True) for value in enums]
        if len(encoded) != len(set(encoded)):
            warnings.append(f"原文 {field['path']} 的枚举值重复，需结合字段说明核对。")
    groups = set()
    for field in record['requestFields']:
        match = re.search(r'【与(.+?)组成多选一参数', field['description'])
        if match:
            groups.add(tuple(sorted({field['path'], *re.findall(r'[A-Za-z][A-Za-z0-9_]*', match[1])})))
    for group in sorted(groups):
        if any(isinstance(example, dict) and sum(key in example for key in group) > 1
               for example in record['requestExamples']):
            warnings.append('原文请求示例同时填写互斥参数 ' + '、'.join(group) + '；调用时只能选择其中一个。')
    return list(dict.fromkeys(warnings))


def parse_reference(text, *, filename="reference.md"):
    anchors = list(re.finditer(r'<a id="(api-(\d{3}))"></a>', text))
    records = []
    for index, anchor in enumerate(anchors):
        block = text[anchor.end():anchors[index + 1].start() if index + 1 < len(anchors) else len(text)]
        info = next((table for table in tables(block) if table[0] == ["项目", "定义"]), None)
        if not info:
            raise ValueError(f"Missing metadata table for {anchor[1]}")
        meta = {row[0]: row[1] for row in info[1:]}
        input_text = between(block, "**输入参数**", "**cURL 获取示例（请求示例）**")
        response_text = between(block, "**HTTP 200 输出参数（完整展开）**", "**HTTP 200 完整返回报文（响应示例）**")
        request_fields, parameters, response_fields = [], [], []
        for table in tables(input_text):
            if table[0][0] == "字段路径":
                request_fields = table_fields(table)
            elif table[0][0] == "名称":
                for row in table[1:]:
                    if len(row) < 8:
                        raise ValueError(f"Incomplete parameter table for {anchor[1]}")
                    parameters.append(dict(name=row[0], location=row[1], required=row[2], type=row[3],
                                           description=row[4], enum=row[5], default=row[6], example=row[7]))
        for table in tables(response_text):
            if table[0][0] == "字段路径":
                response_fields = table_fields(table)
                break
        examples, warnings = {"request": [], "response": []}, []
        response_position = block.find("**HTTP 200 输出参数")
        for example in re.finditer(r"```json\s*\n(.*?)\n```", block, re.S):
            kind = "response" if example.start() > response_position >= 0 else "request"
            try:
                examples[kind].append(json.loads(example[1]))
            except ValueError:
                warnings.append(f"invalid_{kind}_example")
        category_path = meta["目录"].split(" / ")
        record = {
            "id": anchor[1], "number": int(anchor[2]), "title": meta["API 名称"],
            "category": category_path[0], "categoryPath": category_path,
            "method": meta["HTTP 方法"], "path": meta["接口路径"],
            "operationId": meta["工具 ID / operationId"], "level": meta.get("API等级", ""),
            "entitlement": meta.get("权益", ""),
            "description": clean(between(block, "**说明**", "**获取方式与鉴权**")),
            "parameters": parameters, "requestFields": request_fields, "responseFields": response_fields,
            "requestBodyRequired": "请求体必填：是" in input_text,
            "requestSchema": expanded_schema(request_fields),
            "responseSchema": expanded_schema(response_fields),
            "requestExamples": examples["request"], "responseExamples": examples["response"],
            "sourceWarnings": warnings,
        }
        if record["method"] not in {"GET", "POST", "PUT", "PATCH", "DELETE"} or not record["path"].startswith("/"):
            raise ValueError(f"Invalid operation {record['id']}")
        record['sourceWarnings'].extend(semantic_warnings(record))
        records.append(record)
    keys = [(item["method"], item["path"]) for item in records]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate method and path in reference")
    if [item["number"] for item in records] != list(range(1, len(records) + 1)):
        raise ValueError("Reference IDs must be consecutive and ordered")
    identifiers = Counter(item['operationId'] for item in records)
    for item in records:
        if identifiers[item['operationId']] > 1:
            peers = '、'.join(row['id'] for row in records if row['operationId'] == item['operationId'])
            item['sourceWarnings'].append(f"原文 operationId 与其他接口重复（{peers}），请使用各自的 API 编号定位。")
    counts = Counter(item["category"] for item in records)
    return {"version": 1, "sourceFile": filename, "sourceSha256": hashlib.sha256(text.encode()).hexdigest(),
            "reference_total": len(records), "categoryCounts": dict(counts),
            "methodCounts": dict(Counter(item["method"] for item in records)), "operations": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = parse_reference(args.source.read_text(), filename=args.source.name)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: value for key, value in result.items() if key != "operations"}, ensure_ascii=False))


if __name__ == "__main__":
    main()

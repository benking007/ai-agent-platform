#!/usr/bin/env python3
"""Refresh the 300-item review from explicit runtime bindings, without contacting data sources."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

SERVICE = Path(__file__).resolve().parents[1]
REPO = SERVICE.parents[1]
sys.path.insert(0, str(SERVICE))

from compat.registry import EXPANSIONS, MAPPING_VERSION, OPERATIONS, reference

VERIFIED_GAPS = {
    166: "已有公开研报原评级、机构名和发布日期，但参考date定义为报告完成时间，源无该时间；AP...报告ID不符合int32，供应商机构码命名空间未知，T年EPS不直接等于T+1。只能复用已发布研报元数据，不能强转身份或时间。",
    167: "目前只有逐份公开研报原评级，缺可核对的前后评级配对和变动生效时点；不能由单条当前评级虚构变动。",
    205: "就业与社会保险需要对应官方人口/参保统计系列和统计期；PMI从业人员指数不是就业人数或参保人数，当前宏观镜像不能替代。",
    282: "现有THS共识表有forecast_year、eps及analyst_count，但没有asof/observed/updated版本时点；无法证明历史日可得性或当时FY1基年，不能给无时点快照补造日期。",
    284: "现有共识事实主要是EPS；原文subjectCode枚举要求净利/收入/成本等，不能把每股收益改名为绝对利润或收入。需要相应原始预测科目及版本时点。",
    285: "公开研报存在买入/增持等原文评级，但参考评级统计/评分的覆盖、时间窗和机构量表没有等价证明；需另建完整范围、量表和明确版本方法后发布。",
}


def response_fields(operation):
    schema = operation.response.model_json_schema()
    definitions = schema.get("$defs", {})

    def resolve(value):
        return definitions.get(value.get("$ref", "").rsplit("/", 1)[-1], value)

    data = resolve(schema["properties"]["data"])
    if "items" in data:
        data = resolve(data["items"])
    return list(data.get("properties", {}))


def evidence(repository, relative, anchor, finding, ifund):
    root = REPO if repository == "ai-platform" else ifund
    path = root / relative
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next((i for i, line in enumerate(lines, 1) if anchor in line), None)
    if index is None:
        return None
    return dict(repository=repository, path=relative, line=index, anchor=anchor, finding=finding)


def refresh(ifund):
    target = SERVICE / "contracts/source_readiness.json"
    document = json.loads(target.read_text())
    native = {(op.method, op.path): op for op in OPERATIONS}
    prior = {row["id"]: row for row in document["operations"]}
    market = json.loads((SERVICE / "contracts/market_domain_readiness.json").read_text())
    market_rows = {row["id"]: row for row in market["operations"]}
    rows = []
    for seed in reference()["operations"]:
        row = prior[seed["id"]]
        operation = native.get((seed["method"], seed["path"]))
        row["published"] = {
            "mapping_version": MAPPING_VERSION,
            "status": ("full" if operation.coverage == "full" else "partial") if operation else "unpublished",
            "current_request_fields": list(operation.request.model_fields) if operation else [],
            "current_response_fields": response_fields(operation) if operation else [],
            "implementation_note": operation.description if operation else None,
            "source_path": operation.source_path if operation else None,
            "upstream": operation.upstream if operation else None,
        }
        retained = [evidence(item["repository"], item["path"], item["anchor"], item["finding"], ifund)
                    for item in row["evidence"]]
        row["evidence"] = [item for item in retained if item]
        if operation:
            row["readiness"] = "可直接复用" if operation.coverage == "full" else "已实现字段子集"
            row["reason"] = operation.description
            row["next_action"] = (
                "维持真实覆盖、修订与边界回归；部署前执行对应迁移及采集。"
                if operation.coverage == "full" else
                "按实际字段和方法说明验收；扩列须另验来源、授权、单位、覆盖及披露时点。"
            )
            for module in EXPANSIONS:
                owns = any((spec["method"] if "method" in spec else "POST", spec["path"])
                           == (operation.method, operation.path) for spec in module.OPERATIONS)
                owns = owns or operation.id in getattr(module, "OVERRIDES", {})
                if owns:
                    relative = str(Path(module.__file__).resolve().relative_to(REPO))
                    item = evidence("ai-platform", relative, "OPERATIONS" if module.OPERATIONS else "OVERRIDES",
                                    "当前公开请求/响应字段、固定源绑定及映射校验。", ifund)
                    if item:
                        row["evidence"].append(item)
            if operation.upstream == "ifund":
                item = evidence("ifund", "backend/app/open_data/product_routes.py", "def ",
                                "独立基金产品的固定本地只读查询，不在请求中启动采集。", ifund)
                if item:
                    row["evidence"].append(item)
        elif seed["id"] in market_rows:
            row["reason"] = market_rows[seed["id"]]["implementation_note"]
            row["next_action"] = "补齐此项明确列出的事实源、方法或分类关系后，完成真实样例及边界验收再发布。"
        elif seed["number"] in VERIFIED_GAPS:
            row["reason"] = VERIFIED_GAPS[seed["number"]]
            row["next_action"] = "取得对应角色和时点明确的原始事实，或先定义可验收的独立方法；不借相近字段填补语义。"
        if not row["evidence"]:
            row["evidence"] = [evidence(
                "ai-platform", "services/fin_data_compat/compat/reviewed_products.py", "OPERATIONS",
                "仅完整参照合同草案；当前没有可调用原生绑定，不作为数据已存在的证明。", ifund)]
        unique = {(item["repository"], item["path"], item["anchor"]): item for item in row["evidence"]}
        row["evidence"] = list(unique.values())
        row["priority_rank"] = None
        rows.append(row)

    unpublished = {row["id"] for row in rows if row["published"]["status"] == "unpublished"}
    priorities = [key for key in document["priority_next_30"] if key in unpublished]
    priorities.extend(row["id"] for row in rows if row["id"] in unpublished and row["id"] not in priorities)
    priorities = priorities[:30]
    rank = {key: i for i, key in enumerate(priorities, 1)}
    for row in rows:
        row["priority_rank"] = rank.get(row["id"])
    document["operations"] = rows
    document["definitions"]["已实现字段子集"] = "有原生固定查询或明确版本计算链及回归；仅已公开字段，不等于完整参照、生产部署或全量实数验收。"
    document["audited_at"] = date.today().isoformat()
    document["reference_catalog_sha256"] = hashlib.sha256((SERVICE / "contracts/reference_catalog.json").read_bytes()).hexdigest()
    document["scope"].update(
        ai_platform_root="repository-relative", ifund_checkout="independent-ifund-repository",
        scope_note="运行时绑定与源码证据快照；实数验证另见各域审计记录。此生成器不访问网络或生产库，也不把声明合同计为原生实现。",
        runtime_expansions=[module.__name__ for module in EXPANSIONS],
    )
    document["summary"].update(
        by_readiness=dict(Counter(row["readiness"] for row in rows)),
        by_publication=dict(Counter(row["published"]["status"] for row in rows)),
        priority_count=len(priorities),
    )
    # Earlier snapshots included one-time static route counts. They are not
    # runtime/publication metrics and must not survive as stale current facts.
    for key in ("fin_data_route_files", "fin_data_static_decorators", "tushare_extended_names", "ifund_route_files"):
        document["summary"].pop(key, None)
    document["priority_next_30"] = priorities
    external = {}
    for row in rows:
        for item in row["evidence"]:
            if item["repository"] == "ifund":
                external.setdefault(item["path"], set()).add(item["anchor"])
    document["external_evidence_review"] = {
        "repository": "ifund", "verification": "manual_static_code_review",
        "files": [{"path": path, "anchors": sorted(anchors),
                   "sha256": hashlib.sha256((ifund / path).read_bytes()).hexdigest()}
                  for path, anchors in sorted(external.items())],
    }
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    publication = document["summary"]["by_publication"]
    lines = ["# 开放平台 300 项接口就绪盘点", "",
             f"更新：{document['audited_at']}；mappingVersion={MAPPING_VERSION}。",
             f"当前原生绑定 {len(native)} 项：完整合同 {publication.get('full', 0)} 项、字段子集 {publication.get('partial', 0)} 项；未发布 {publication.get('unpublished', 0)} 项。", "",
             "完整合同草案、原生实现、真实样例验证、生产上线是四个独立状态。草案不计入原生数量；字段子集不代表与外部供应商全部字段或专有方法等价。", "",
             "公开查询只读本地事实或镜像；迁移与采集由运维离线执行。未覆盖窗口返回50301，数据契约损坏返回50302，失败不扣额度。实数样本、许可和来源水位分别记录在各域审计中。", "",
             "逐项源码、当前字段、原文字段、来源说明与字段边界详见 [source_readiness.json](../contracts/source_readiness.json)。", "",
             "重新生成（不连接生产）：", "", "```sh",
             "python scripts/audit_market_catalog.py --write",
             "python scripts/refresh_source_readiness.py --ifund-checkout /path/to/ifund",
             "python -m pytest -q tests/test_source_readiness.py", "```", "",
             "## 逐项状态", "", "| ID | 接口 | 状态 | 当前字段数 |", "|---|---|---|---:|"]
    lines.extend(f"| {row['id']} | {row['title']} | {row['published']['status']} | {len(row['published']['current_response_fields'])} |" for row in rows)
    (SERVICE / "docs/source-readiness.md").write_text("\n".join(lines) + "\n")
    return document["summary"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ifund-checkout", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(refresh(args.ifund_checkout.resolve()), ensure_ascii=False))

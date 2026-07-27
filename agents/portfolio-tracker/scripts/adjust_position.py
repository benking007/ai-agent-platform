"""adjust_position — 持仓调整 CLI

用法：
  python3 scripts/adjust_position.py --code 002207 --action sell --pct 5 --reason "减黄金板块集中度 Step 1"
  python3 scripts/adjust_position.py --code GOLD_ETF_PHYS --action buy --pct 5 --reason "金价回调位加仓"
  python3 scripts/adjust_position.py --code 022184 --action add --weight 4.13 --return-pct 4.0 --name "富国全球科技互联网 QDII"

  --dry-run            预览不写
  --force              代码不在基金目录里也允许（如股票 / 实物黄金）

流程：
  1. 加载 positions.yaml
  2. 若 add 动作 → 校验 code 是否已存在；按基金目录验证名字
  3. 若 buy/sell → 查找现有 entry，调整 weight_pct，差额加到 / 减自 余额宝(YEB_CASH)
  4. 写入 history 段
  5. 备份原文件到 positions.yaml.bak.YYYYMMDD-HHMMSS
  6. 写新 positions.yaml + 打印 diff
"""
from __future__ import annotations
import argparse
import difflib
import shutil
import sys
import time
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

POSITIONS_YAML = SCRIPT_DIR.parent / "positions.yaml"

# 余额宝代号（释放/吸收差额）
CASH_CODE = "YEB_CASH"


def _load_positions() -> dict:
    with open(POSITIONS_YAML, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _save_positions(data: dict, dry_run: bool = False) -> str:
    """落盘并返回 diff 字符串。"""
    with open(POSITIONS_YAML, encoding="utf-8") as f:
        old = f.read()
    new = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)
    diff = "\n".join(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile="positions.yaml (old)", tofile="positions.yaml (new)",
        lineterm="",
    ))
    if dry_run:
        return diff
    # 备份
    ts = time.strftime("%Y%m%d-%H%M%S")
    backup = POSITIONS_YAML.with_suffix(f".yaml.bak.{ts}")
    shutil.copy2(POSITIONS_YAML, backup)
    with open(POSITIONS_YAML, "w", encoding="utf-8") as f:
        f.write(new)
    return diff + f"\n\nBackup: {backup}"


def _normalize_code(code: str) -> str:
    """6 位代码补全，特殊码（GOLD_ETF_PHYS / YEB_CASH）原样。"""
    code = (code or "").strip().upper()
    if code in (CASH_CODE, "GOLD_ETF_PHYS"):
        return code
    bare = code.split(".")[0]
    if bare.isdigit() and len(bare) == 6:
        # 加 .OF 后缀给基金
        if not code.endswith(".OF") and not code.endswith(".SZ") and not code.endswith(".SH"):
            return f"{bare}.OF"
        return code
    return code


def _find_position(positions: list[dict], code: str) -> int | None:
    for i, p in enumerate(positions):
        if p.get("code") == code:
            return i
    return None


def _verify_fund_code(code: str) -> dict | None:
    """通过 em_fund_meta lookup。code 是 6 位数字时才查。"""
    bare = code.split(".")[0]
    if not bare.isdigit() or len(bare) != 6:
        return None
    try:
        from em_fund_meta import lookup_fund
        return lookup_fund(bare)
    except Exception:  # noqa: BLE001
        return None


def cmd_buy_or_sell(args) -> int:
    """加仓 / 减仓现有标的，对应增/减 weight_pct，差额从 / 到 YEB_CASH。"""
    data = _load_positions()
    positions = data.get("positions", [])

    code = _normalize_code(args.code)
    idx = _find_position(positions, code)
    if idx is None:
        print(f"❌ 持仓中找不到 {code}，请用 --action add 新增", file=sys.stderr)
        return 1

    cash_idx = _find_position(positions, CASH_CODE)
    if cash_idx is None:
        print(f"❌ 持仓中找不到现金账户 {CASH_CODE}", file=sys.stderr)
        return 1

    target = positions[idx]
    cash = positions[cash_idx]

    delta = float(args.pct)
    if args.action == "sell":
        delta = -delta

    weight_before = float(target.get("weight_pct", 0))
    weight_after = round(weight_before + delta, 2)
    if weight_after < 0:
        print(f"❌ 减仓后 {code} 仓位 < 0", file=sys.stderr)
        return 1

    cash_before = float(cash.get("weight_pct", 0))
    cash_after = round(cash_before - delta, 2)
    if cash_after < 0:
        print(f"❌ 现金账户余额不足（{cash_before:.2f} - {delta:.2f} < 0）", file=sys.stderr)
        return 1

    today = time.strftime("%Y-%m-%d")
    action_str = "加仓" if args.action == "buy" else "减仓"
    target["weight_pct"] = weight_after
    target["last_action"] = f"{today} {action_str} {abs(delta):.2f}%（{weight_before:.2f}% → {weight_after:.2f}%）"
    cash["weight_pct"] = cash_after
    cash["last_action"] = f"{today} 净流入 {-delta:+.2f}%（来自 {target.get('name', code)} 调仓）"

    # 加 history
    history = data.setdefault("history", [])
    history.append({
        "date": today,
        "code": code,
        "op": action_str,
        "delta_pct": round(delta, 2),
        "weight_before": weight_before,
        "weight_after": weight_after,
        "plan_step": args.reason or "—",
        "notes": args.notes or "",
    })

    diff = _save_positions(data, dry_run=args.dry_run)
    print(diff[:3000])
    print(f"\n✅ {code} {action_str} {abs(delta):.2f}%: {weight_before:.2f}% → {weight_after:.2f}%；现金 {cash_before:.2f}% → {cash_after:.2f}%")
    if args.dry_run:
        print("（dry-run，未写文件）")
    return 0


def cmd_add(args) -> int:
    """新增持仓项。"""
    data = _load_positions()
    positions = data.get("positions", [])

    code = _normalize_code(args.code)
    if _find_position(positions, code) is not None:
        print(f"❌ {code} 已在持仓中，请用 --action buy 加仓", file=sys.stderr)
        return 1

    # 验证基金代码
    meta = _verify_fund_code(code)
    if not meta and not args.force:
        print(f"❌ {code} 不在基金目录中（用 --force 跳过验证）", file=sys.stderr)
        return 1

    cash_idx = _find_position(positions, CASH_CODE)
    if cash_idx is None:
        print(f"❌ 持仓中找不到 {CASH_CODE}", file=sys.stderr)
        return 1
    cash = positions[cash_idx]

    weight = float(args.weight)
    cash_before = float(cash.get("weight_pct", 0))
    cash_after = round(cash_before - weight, 2)
    if cash_after < 0:
        print(f"❌ 现金不足：{cash_before:.2f}% - {weight:.2f}% < 0", file=sys.stderr)
        return 1

    today = time.strftime("%Y-%m-%d")
    name = args.name or (meta or {}).get("name") or "?"
    fund_type = (meta or {}).get("fund_type") or "?"

    new_entry = {
        "code": code,
        "name": name,
        "category": args.category or "qdii_fund",
        "weight_pct": weight,
        "return_pct": float(args.return_pct or 0),
        "last_action": f"{today} 新增 +{weight:.2f}%",
        "thesis_status": "🟢",
        "notes": args.notes or "",
    }
    positions.append(new_entry)
    cash["weight_pct"] = cash_after
    cash["last_action"] = f"{today} 净流出 -{weight:.2f}%（新增 {name}）"

    history = data.setdefault("history", [])
    history.append({
        "date": today,
        "code": code,
        "op": "新增",
        "delta_pct": weight,
        "weight_before": 0,
        "weight_after": weight,
        "plan_step": args.reason or "—",
        "notes": args.notes or "",
    })

    diff = _save_positions(data, dry_run=args.dry_run)
    print(diff[:3000])
    print(f"\n✅ 新增 {code} {name}: 仓位 {weight:.2f}%；现金 {cash_before:.2f}% → {cash_after:.2f}%")
    if meta:
        print(f"  基金类型：{fund_type}")
    if args.dry_run:
        print("（dry-run，未写文件）")
    return 0


def cmd_list(_args) -> int:
    """列出当前持仓。"""
    data = _load_positions()
    total = 0
    print(f"{'代号':18s} {'名称':30s} {'仓位':>7s} {'收益率':>7s} {'状态':>5s}")
    print("─" * 75)
    for p in data.get("positions", []):
        total += float(p.get("weight_pct", 0))
        print(
            f"{p.get('code',''):18s} "
            f"{(p.get('name','') or '')[:28]:30s} "
            f"{p.get('weight_pct',0):>6.2f}% "
            f"{p.get('return_pct',0):>+6.1f}% "
            f"{p.get('thesis_status',''):>5s}"
        )
    print("─" * 75)
    print(f"{'合计':48s} {total:>6.2f}%")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="持仓调整 CLI")
    ap.add_argument("--code", required=False, help="标的代码 (6 位基金/股票，或特殊 GOLD_ETF_PHYS / YEB_CASH)")
    ap.add_argument("--action", choices=["buy", "sell", "add", "list"], required=True)
    ap.add_argument("--pct", type=float, help="加/减仓 pct，仅 buy/sell 用")
    ap.add_argument("--weight", type=float, help="新增初始仓位 pct，仅 add 用")
    ap.add_argument("--return-pct", type=float, default=0, help="新增标的当前浮盈，仅 add 用")
    ap.add_argument("--name", help="新增 name 覆盖（默认从基金目录查）")
    ap.add_argument("--category", help="新增 category（默认 qdii_fund）")
    ap.add_argument("--reason", help="操作原因 / plan_step")
    ap.add_argument("--notes", help="附加说明")
    ap.add_argument("--force", action="store_true", help="跳过基金目录验证")
    ap.add_argument("--dry-run", action="store_true", help="只打印 diff 不写文件")
    args = ap.parse_args()

    if args.action == "list":
        return cmd_list(args)
    if not args.code:
        print("❌ buy/sell/add 必须指定 --code", file=sys.stderr)
        return 1
    if args.action in ("buy", "sell"):
        if args.pct is None:
            print("❌ buy/sell 必须指定 --pct", file=sys.stderr)
            return 1
        return cmd_buy_or_sell(args)
    if args.action == "add":
        if args.weight is None:
            print("❌ add 必须指定 --weight", file=sys.stderr)
            return 1
        return cmd_add(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())

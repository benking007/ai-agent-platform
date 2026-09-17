"""校验脚本库参数的双语短名及枚举显示名；有问题时退出码为 1。

默认扫描本服务 templates/task_scripts，也可传入其他目录。
*.task.json 是任务包配置，不计入脚本数；无 paramsSchema 的内部脚本计 0 参数。
枚举逐值核对人工审定的中英对照，避免仅校验长度而漏掉错序。
新增枚举值时须同步扩充 ENUM_LABELS，未知值会报错而非跳过顺序检查。
"""

import argparse
import json
from pathlib import Path

DEFAULT_DIRECTORY = Path(__file__).resolve().parents[1] / "templates" / "task_scripts"
ENUM_LABELS = {
    "market": {
        "A": ("A股", "A-shares"),
        "HK": ("港股", "HK stocks"),
        "US": ("美股", "US stocks"),
    },
    "pool_type": {
        "auto": ("自动（连红K榜）", "Auto (red-K ranking)"),
        "list": ("自定义清单", "Custom list"),
        "top": ("榜单", "Ranking"),
        "index": ("指数成分", "Index constituents"),
        "industry": ("行业成分", "Industry constituents"),
        "leaders": ("行业龙头", "Industry leaders"),
        "screen": ("全市场筛选", "Market screen"),
        "watchlist": ("自选池", "Watchlist"),
    },
    "top_by": {
        "consecutive": ("连红天数", "Consecutive red days"),
        "red_days": ("红K天数", "Red days"),
        "change": ("30日涨幅", "30-day change"),
    },
}


def nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def check_parameter(name, spec):
    """返回单个参数的问题，枚举标签按 enum 的索引逐项核对。"""
    if not isinstance(spec, dict):
        return ["参数定义必须是对象"]
    problems = []
    for key in ("title", "titleEn"):
        if not nonempty_text(spec.get(key)):
            problems.append(f"{key} 必须是非空字符串")
    title = spec.get("title")
    if isinstance(title, str) and len(title) > 8:
        problems.append("title 超过 8 字")
    if "enum" not in spec:
        return problems
    values = spec["enum"]
    if not isinstance(values, list) or not values:
        return problems + ["enum 必须是非空数组"]
    expected_labels = ENUM_LABELS.get(name, {})
    for index, value in enumerate(values):
        if not isinstance(value, str) or value not in expected_labels:
            problems.append(f"enum[{index}]={value!r} 缺少审定对照，请扩充 ENUM_LABELS")
    for language, key in enumerate(("enumNames", "enumNamesEn")):
        labels = spec.get(key)
        if not isinstance(labels, list):
            problems.append(f"{key} 必须是数组")
            continue
        if len(labels) != len(values):
            problems.append(
                f"{key} 长度 {len(labels)} 与 enum 长度 {len(values)} 不一致"
            )
        for index, label in enumerate(labels):
            if not nonempty_text(label):
                problems.append(f"{key}[{index}] 必须是非空字符串")
                continue
            if index >= len(values):
                continue
            value = values[index]
            expected = expected_labels.get(value) if isinstance(value, str) else None
            if expected is not None and label != expected[language]:
                problems.append(
                    f"{key}[{index}]={label!r} 与 enum[{index}]={value!r} "
                    f"不对应，应为 {expected[language]!r}"
                )
    return problems


def check_file(path):
    """返回参数数、枚举参数数和带参数位置的问题列表。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return 0, 0, [f"无法读取 JSON：{exc}"]
    if not isinstance(data, dict):
        return 0, 0, ["JSON 顶层必须是对象"]
    if path.name.endswith(".task.json"):
        return 0, 0, []
    if "paramsSchema" not in data:
        problems = [] if data.get("internal") is True else ["缺少 paramsSchema"]
        return 0, 0, problems
    schema = data["paramsSchema"]
    if not isinstance(schema, dict) or not isinstance(
        schema.get("properties", {}), dict
    ):
        return 0, 0, ["paramsSchema 及其 properties 必须是对象"]
    properties = schema.get("properties", {})
    problems = []
    enum_count = 0
    for name, spec in properties.items():
        enum_count += isinstance(spec, dict) and "enum" in spec
        problems.extend(f"{name}: {issue}" for issue in check_parameter(name, spec))
    return len(properties), enum_count, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=DEFAULT_DIRECTORY)
    args = parser.parse_args(argv)
    paths = sorted(args.directory.glob("*.json"))
    script_count = param_count = enum_count = task_count = 0
    problems = []
    print("| 文件 | 参数数 | 枚举参数数 | 问题数 |")
    print("| --- | ---: | ---: | ---: |")
    if not paths:
        problems.append(f"{args.directory}: 未找到 JSON 文件")
    for path in paths:
        params, enums, issues = check_file(path)
        if path.name.endswith(".task.json"):
            task_count += 1
        else:
            script_count += 1
        param_count += params
        enum_count += enums
        problems.extend(f"{path.name}: {issue}" for issue in issues)
        print(f"| {path.name} | {params} | {enums} | {len(issues)} |")
    print("\n| 脚本数 | 参数数 | 枚举参数数 | 任务包数 | 问题数 |")
    print("| ---: | ---: | ---: | ---: | ---: |")
    print(
        f"| {script_count} | {param_count} | {enum_count} | "
        f"{task_count} | {len(problems)} |"
    )
    for issue in problems:
        print(f"- {issue}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

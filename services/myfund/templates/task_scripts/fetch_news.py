#!/usr/bin/env python3
"""拉取资讯：tasksdk.news，stdout 仅一行 JSON。"""

from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_tasksdk, normalize_security


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch news via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    page_size = max(
        1, min(int(params.get("page_size") or params.get("limit") or 20), 200)
    )
    print(
        f"fetch_news task={args.task_id} date={args.date} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = load_tasksdk()
    try:
        if params.get("symbol") is not None:
            # The news feed is global; security context does not filter it.
            params["symbol"], params["market"] = normalize_security(
                params["symbol"], params.get("market")
            )
        fn = getattr(sdk, "news", None)
        if fn is None:
            raise RuntimeError("tasksdk.news 不可用")
        data = fn(page_size=page_size)
        if not isinstance(data, dict):
            data = {"records": data}
        emit(True, data=data)
        return 0
    except Exception as exc:  # noqa: BLE001 - single-line script error protocol
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Library quote source for a workflow watch or data_script node."""

import argparse
import json

import tasksdk
from _common import normalize_security


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--params", required=True)
    args = parser.parse_args()
    try:
        params = json.loads(args.params)
        symbol, market = normalize_security(params["symbol"], params.get("market"))
        data = tasksdk.quote(symbol, market=market)
        result = {"ok": True, "data": data}
    except Exception as exc:  # noqa: BLE001 - single-line script protocol
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

"""Library quote source for a workflow watch or data_script node."""

import argparse
import json

import tasksdk


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--params", required=True)
    args = parser.parse_args()
    try:
        params = json.loads(args.params)
        data = tasksdk.quote(params["symbol"], market=params.get("market", "A"))
        result = {"ok": True, "data": data}
    except Exception as exc:  # noqa: BLE001 - single-line script protocol
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()

"""``python -m invstbot_selfhost [serve|mock-findata] [--host H] [--port P]``."""
from __future__ import annotations

import argparse
import logging


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="invstbot-selfhost")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "mock-findata"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    import uvicorn

    if args.command == "mock-findata":
        from .mock_findata import create_mock_findata_app

        uvicorn.run(create_mock_findata_app(), host=args.host, port=args.port or 8100)
        return
    from .app import create_app

    uvicorn.run(create_app(), host=args.host, port=args.port or 8000)


if __name__ == "__main__":
    main()

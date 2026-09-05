"""iFund MCP 桥的持仓参数透传契约。"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
MCP = ROOT / "scripts" / "ifund_mcp.mjs"
NODE = os.environ.get("MYFUND_NODE", "node")


class _Handler(BaseHTTPRequestHandler):
    """记录请求并返回一条不含虚构债券指标的持仓。"""

    def do_GET(self) -> None:  # noqa: N802
        """处理测试 GET。"""
        self.server.last_path = self.path
        body = json.dumps(
            {
                "quarter": "2026Q2",
                "quarters": ["2026Q2"],
                "holdings": [
                    {
                        "fund_code": "000003",
                        "holding_type": "bond",
                        "asset_code": "019792",
                        "asset_name": "25国债19",
                        "hold_ratio": 5.47,
                    }
                ],
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args) -> None:
        """关闭测试 HTTP 日志。"""


class IfundMcpBridgeTests(unittest.TestCase):
    """验证 holding_type 与报告期别名能到达 iFund REST。"""

    def test_bond_holding_params_are_forwarded(self) -> None:
        """债券类型、报告期和 limit 均应原样或规范化后透传。"""
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env = {
            **os.environ,
            "IFUND_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        }
        try:
            proc = subprocess.run(
                [
                    NODE,
                    str(MCP),
                    "--eval-tool",
                    "fund_holdings",
                    json.dumps(
                        {
                            "code": "000003",
                            "holding_type": "bond",
                            "report_period": "20260630",
                            "limit": 20,
                        }
                    ),
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        request = urlparse(server.last_path)
        self.assertEqual(request.path, "/api/fund/000003/holdings")
        self.assertEqual(
            parse_qs(request.query),
            {
                "holding_type": ["bond"],
                "quarter": ["2026Q2"],
                "limit": ["20"],
            },
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        holding = payload["data"]["holdings"][0]
        self.assertEqual(holding["holding_type"], "bond")
        self.assertNotIn("duration", holding)
        self.assertNotIn("credit_rating", holding)


if __name__ == "__main__":
    unittest.main()

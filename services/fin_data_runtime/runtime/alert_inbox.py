"""Internal authenticated Alertmanager sink: durable alerts without external messaging."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time


def create_server(host, port, database, token):
    if len(token) < 32:
        raise ValueError("strong operator token required")
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS alerts(fingerprint TEXT PRIMARY KEY,status TEXT NOT NULL,"
                     "payload TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL)")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # no bodies, tokens or public identity in access logs

        def reply(self, status, body):
            encoded = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def authenticated(self):
            return secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token)

        def do_GET(self):  # pylint: disable=invalid-name
            if self.path == "/health":
                return self.reply(200, {"service": "financial-alert-inbox", "status": "ok"})
            if not self.authenticated():
                return self.reply(401, {"error": "unauthorized"})
            if self.path != "/alerts":
                return self.reply(404, {"error": "not_found"})
            with sqlite3.connect(database) as conn:
                rows = conn.execute("SELECT status,payload,first_seen,last_seen FROM alerts ORDER BY last_seen DESC LIMIT 200").fetchall()
            return self.reply(200, {"items": [{"status": row[0], "alert": json.loads(row[1]), "first_seen": row[2],
                                             "last_seen": row[3]} for row in rows]})

        def do_POST(self):  # pylint: disable=invalid-name
            if not self.authenticated():
                return self.reply(401, {"error": "unauthorized"})
            if self.path != "/alerts":
                return self.reply(404, {"error": "not_found"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 256000:
                    return self.reply(413, {"error": "body_budget"})
                body = json.loads(self.rfile.read(length))
                alerts = body["alerts"]
                if not isinstance(alerts, list) or len(alerts) > 30:
                    raise ValueError("alert budget")
                prepared = []
                for alert in alerts:
                    fingerprint = alert["fingerprint"]
                    if not isinstance(fingerprint, str) or not 1 <= len(fingerprint) <= 128 or alert.get("status") not in {"firing", "resolved"}:
                        raise ValueError("invalid alert")
                    if not isinstance(alert.get("labels"), dict) or not isinstance(alert.get("annotations"), dict):
                        raise ValueError("invalid alert labels")
                    prepared.append((fingerprint, alert["status"], json.dumps(alert, ensure_ascii=False), time.time(), time.time()))
                with sqlite3.connect(database) as conn:
                    conn.executemany("INSERT INTO alerts VALUES(?,?,?,?,?) ON CONFLICT(fingerprint) DO UPDATE SET "
                                     "status=excluded.status,payload=excluded.payload,last_seen=excluded.last_seen", prepared)
                    conn.execute("DELETE FROM alerts WHERE status='resolved' AND last_seen<?", (time.time() - 30 * 86400,))
                return self.reply(200, {"accepted": len(prepared)})
            except (KeyError, ValueError, TypeError):
                return self.reply(400, {"error": "invalid_alert"})

    return ThreadingHTTPServer((host, port), Handler)


def main():
    token = Path(os.environ["OPS_TOKEN_FILE"]).read_text().strip()
    server = create_server("0.0.0.0", 8080, os.getenv("ALERT_DATABASE", "/data/alerts.sqlite3"), token)
    server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    main()

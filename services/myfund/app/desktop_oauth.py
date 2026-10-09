"""Ephemeral browser-login handoff. The desktop verifier never enters a URL."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time


class FlowError(ValueError):
    pass


class DesktopOAuthFlows:
    def __init__(self, *, ttl=600, capacity=1000, clock=time.time):
        self.ttl, self.capacity, self.clock = ttl, capacity, clock
        self.lock = threading.Lock()
        self.flows = {}

    def _get(self, flow_id):
        flow = self.flows.get(flow_id)
        if not flow or flow["expire"] <= self.clock():
            self.flows.pop(flow_id, None)
            raise FlowError("登录请求无效或已过期，请重新登录")
        return flow

    def create(self, challenge):
        if not isinstance(challenge, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge):
            raise FlowError("Invalid code challenge")
        with self.lock:
            now = self.clock()
            self.flows = {key: value for key, value in self.flows.items() if value["expire"] > now}
            if len(self.flows) >= self.capacity:
                raise FlowError("登录请求较多，请稍后重试")
            flow_id = secrets.token_urlsafe(32)
            self.flows[flow_id] = {"challenge": challenge, "expire": now + self.ttl, "status": "pending"}
            return flow_id

    def authorize(self, flow_id, state):
        with self.lock:
            flow = self._get(flow_id)
            if flow["status"] not in ("pending", "authorizing"):
                raise FlowError("此登录请求已处理，请返回客户端")
            flow.update(status="authorizing", state=state)

    def claim(self, flow_id, state):
        with self.lock:
            flow = self._get(flow_id)
            if flow["status"] != "authorizing" or not hmac.compare_digest(flow.get("state", ""), state):
                raise FlowError("登录请求不匹配，请重新登录")
            flow["status"] = "processing"

    def binding(self, flow_id):
        with self.lock:
            flow = self._get(flow_id)
            if flow["status"] != "processing":
                raise FlowError("登录请求已处理")
            flow["status"] = "binding"

    def check_processing(self, flow_id):
        with self.lock:
            if self._get(flow_id)["status"] != "processing":
                raise FlowError("登录请求已处理，请重新登录")

    def check_binding(self, flow_id):
        with self.lock:
            if self._get(flow_id)["status"] != "binding":
                raise FlowError("绑定请求已处理，请重新登录")

    def finish(self, flow_id, *, result=None, error=None):
        with self.lock:
            flow = self._get(flow_id)
            if flow["status"] not in ("processing", "binding"):
                raise FlowError("登录请求已处理")
            flow.update(status="error" if error else "complete", result=result, error=error,
                        expire=min(flow["expire"], self.clock() + 60))

    def _verify(self, flow_id, verifier):
        flow = self._get(flow_id)
        if not isinstance(verifier, str) or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
            raise FlowError("登录请求验证失败")
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
        if not hmac.compare_digest(flow["challenge"], digest):
            raise FlowError("登录请求验证失败")
        return flow

    def poll(self, flow_id, verifier):
        with self.lock:
            flow = self._verify(flow_id, verifier)
            if flow["status"] not in ("complete", "error"):
                return {"status": "pending"}
            self.flows.pop(flow_id)
            return {"status": "error", "error": flow["error"]} if flow["status"] == "error" else {
                "status": "complete", "session": flow["result"]}

    def cancel(self, flow_id, verifier):
        with self.lock:
            self._verify(flow_id, verifier)
            self.flows.pop(flow_id)


desktop_oauth_flows = DesktopOAuthFlows()

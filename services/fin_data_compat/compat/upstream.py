"""Bounded upstream connections to operator-configured services only."""
import asyncio
import time
import httpx

from .errors import APIError


class Upstreams:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(timeout=settings.upstream_timeout,
            follow_redirects=False, limits=httpx.Limits(max_connections=settings.max_inflight * 2,
                                                       max_keepalive_connections=settings.max_inflight))
        self.semaphore = asyncio.Semaphore(settings.max_inflight)
        self.jwt = ""
        self.jwt_expiry = 0.0
        self.jwt_lock = asyncio.Lock()

    async def close(self):
        await self.client.aclose()

    async def _json(self, method, url, **kwargs):
        try:
            async with self.client.stream(method, url, **kwargs) as incoming:
                payload = bytearray()
                async for chunk in incoming.aiter_bytes(chunk_size=65536):
                    if len(payload) + len(chunk) > 4_000_000:
                        raise APIError(503, 50302, "数据服务返回超过单次查询上限")
                    payload.extend(chunk)
                response = httpx.Response(incoming.status_code, content=bytes(payload))
        except httpx.HTTPError as exc:
            raise APIError(503, 50302, "数据服务暂不可用，请稍后重试") from exc
        if response.status_code == 401:
            error = APIError(503, 50302, "数据服务认证暂不可用")
            error.upstream_status = 401
            raise error
        if response.status_code >= 400:
            if response.status_code == 404:
                raise APIError(404, 40402, "未找到对应数据")
            if response.status_code in {400, 422}:
                raise APIError(400, 40001, "查询参数不符合数据服务要求")
            code = 50302
            if response.status_code == 503:
                try:
                    body = response.json()
                    detail = body.get("detail")
                    detail = detail if isinstance(detail, dict) else body
                    if detail.get("code") in {50301, "product_not_ready", "authority_incomplete"} or detail.get("error") == "product_window_incomplete":
                        code = 50301
                except (ValueError, AttributeError):
                    pass
            raise APIError(503, code, "当前数据窗口尚未就绪" if code == 50301 else "数据服务暂不可用，请稍后重试")
        if response.status_code != 200:
            raise APIError(503, 50302, "数据服务返回不可用")
        try:
            return response.json()
        except ValueError as exc:
            raise APIError(503, 50302, "数据服务返回不可用") from exc

    async def _ifund_jwt(self):
        async with self.jwt_lock:
            if self.jwt and time.monotonic() < self.jwt_expiry:
                return self.jwt
            if not self.settings.ifund_pat:
                raise APIError(503, 50302, "基金数据服务尚未配置")
            body = await self._json("POST", self.settings.ifund_url.rstrip("/") + "/api/auth/token/exchange",
                                    headers={"Authorization": "Bearer " + self.settings.ifund_pat})
            token = body.get("access_token") or body.get("token") if isinstance(body, dict) else None
            if not isinstance(token, str) or not token:
                raise APIError(503, 50302, "基金数据服务认证暂不可用")
            self.jwt = token
            self.jwt_expiry = time.monotonic() + 300
            return token

    async def query(self, upstream, path, params, *, trace_id=None):
        async with asyncio.timeout(self.settings.upstream_timeout * 3):
            async with self.semaphore:
                if upstream == "chart":
                    if not self.settings.chart_token:
                        raise APIError(503,50302,"图表服务尚未配置")
                    return await self._json("POST",self.settings.chart_url.rstrip("/")+"/api/open-data/v1"+path,
                        headers={"X-Fin-Data-Token":self.settings.chart_token, **({"X-Trace-ID": trace_id} if trace_id else {})},json=params)
                if upstream == "findata":
                    if not self.settings.findata_token:
                        raise APIError(503, 50302, "行情数据服务尚未配置")
                    headers = {"X-Fin-Data-Token": self.settings.findata_token}
                    base = self.settings.findata_url
                else:
                    headers = {"Authorization": "Bearer " + await self._ifund_jwt()}
                    base = self.settings.ifund_url
                if trace_id:
                    headers["X-Trace-ID"] = trace_id
                # `path` is a constant from our reviewed registry.
                # Absolute /api/... paths (e.g. /api/v1/tushare/us/*) skip the open-data prefix.
                if path.startswith("/api/"):
                    url = base.rstrip("/") + path
                else:
                    url = base.rstrip("/") + "/api/open-data/v1" + path
                try:
                    return await self._json("GET", url, headers=headers, params=params)
                except APIError as exc:
                    if upstream != "ifund" or getattr(exc, "upstream_status", None) != 401:
                        raise
                    if headers["Authorization"] == "Bearer " + self.jwt:
                        self.jwt = ""
                        self.jwt_expiry = 0.0
                    headers["Authorization"] = "Bearer " + await self._ifund_jwt()
                    return await self._json("GET", url, headers=headers, params=params)

    async def exchange(self, code, verifier):
        if not self.settings.client_secret:
            raise APIError(503, 50302, "登录服务尚未配置")
        try:
            response = await self.client.post(
                self.settings.sso_api_origin.rstrip("/") + "/api/auth/data-platform/exchange",
                headers={"X-Data-Platform-Secret": self.settings.client_secret},
                json={"client_id": self.settings.client_id, "code": code,
                      "code_verifier": verifier, "redirect_uri": self.settings.redirect_uri})
        except httpx.HTTPError as exc:
            raise APIError(503, 50302, "登录服务暂不可用") from exc
        if response.status_code != 200:
            raise APIError(401, 40101, "登录链接无效或已过期，请重新登录")
        try:
            body = response.json()
        except ValueError as exc:
            raise APIError(503, 50302, "登录服务返回不可用") from exc
        if not isinstance(body, dict):
            raise APIError(503, 50302, "登录服务返回不可用")
        return body

    async def health(self):
        async def probe(origin, path):
            try:
                headers = {"X-Fin-Data-Token": self.settings.findata_token} if path == "/health" else {}
                result = await self.client.get(origin.rstrip("/") + path, headers=headers, timeout=min(2, self.settings.upstream_timeout))
                return "ok" if result.status_code == 200 else "unavailable"
            except httpx.HTTPError:
                return "unavailable"
        values = await asyncio.gather(probe(self.settings.findata_url, "/health"),
                                      probe(self.settings.ifund_url, "/api/health"))
        return {"findata": values[0], "ifund": values[1]}

    async def readiness(self):
        """Verify authenticated service identities and schema probes, never an SPA's HTTP 200."""
        async def probe(name):
            try:
                if name == "findata":
                    if not self.settings.findata_token:
                        return {"status": "unconfigured"}
                    body = await self._json("GET", self.settings.findata_url.rstrip("/") + "/api/open-data/v1/_ready",
                        headers={"X-Fin-Data-Token": self.settings.findata_token}, timeout=3)
                    valid = body.get("service") == "fin-data-open-data" and body.get("schemaVersion") == 6 and body.get("status") == "ready"
                elif name == "ifund":
                    body = await self._json("GET", self.settings.ifund_url.rstrip("/") + "/api/open-data/v1/_ready",
                        headers={"Authorization": "Bearer " + await self._ifund_jwt()}, timeout=3)
                    valid = body.get("service") == "ifund-open-data" and body.get("schemaVersion") == 6 and body.get("status") == "ready"
                elif name == "sso":
                    if not self.settings.client_secret:
                        return {"status": "unconfigured"}
                    body = await self._json("GET", self.settings.sso_api_origin.rstrip("/") + "/api/auth/data-platform/readiness",
                        headers={"X-Data-Platform-Secret": self.settings.client_secret},
                        params={"client_id": self.settings.client_id, "redirect_uri": self.settings.redirect_uri}, timeout=3)
                    valid = body.get("service") == "data-platform-sso" and body.get("issuer") == self.settings.sso_origin.rstrip("/") and body.get("status") == "ready"
                else:
                    if not self.settings.chart_token:
                        return {"status": "unconfigured"}
                    body = await self._json("GET", self.settings.chart_url.rstrip("/") + "/ready",
                        headers={"X-Fin-Data-Token": self.settings.chart_token}, timeout=3)
                    valid = body.get("service") == "fin-data-chart" and body.get("status") == "ready"
                return {"status": "ok" if valid else "not_ready"}
            except (APIError, TimeoutError, ValueError, AttributeError, httpx.HTTPError):
                return {"status": "unavailable"}
        names = ("findata", "ifund", "sso", "chart")
        values = await asyncio.gather(*(probe(name) for name in names))
        return dict(zip(names, values))

"""Independent public data API and session-protected developer console."""
import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import logging
import re
from pathlib import Path
import secrets
import time
from urllib.parse import urlencode
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, PlainTextResponse
from starlette.exceptions import HTTPException

from .config import Settings
from .contracts import KeyCreate, KeyRotate
from .errors import APIError, error_response
from .mapping import map_page, source_params
from .registry import MAPPING_VERSION, OPERATIONS, PREFIX, catalog, catalog_detail, example_for
from .store import Store
from .upstream import Upstreams
from .limits import BodyLimitMiddleware
from .runtime_status import runtime_status, decorate_catalog

logger = logging.getLogger("fin_data_compat")


def create_app(settings=None, *, http_client=None):
    settings = settings or Settings.from_env()
    store = Store(settings)
    upstream = Upstreams(settings, http_client)

    @asynccontextmanager
    async def lifespan(app):
        if settings.auto_migrate:
            await asyncio.to_thread(store.initialize)
        try:
            yield
        finally:
            await upstream.close()

    app = FastAPI(title="Invstbot 金融数据开放平台", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None)
    app.add_middleware(BodyLimitMiddleware)
    app.state.store = store
    app.state.upstream = upstream
    app.state.settings = settings
    paths = {PREFIX + op.path for op in OPERATIONS}
    operation_lookup = {(op.method, PREFIX + op.path): op for op in OPERATIONS}

    @app.middleware("http")
    async def request_boundary(request, call_next):
        trace = uuid.uuid4().hex
        request.state.trace_id = trace
        request.state.business_code = 0
        reservation = None
        op = None
        started = time.monotonic()
        status = 503
        accounted = request.url.path.startswith(PREFIX + "/") and request.url.path not in {
            PREFIX + "/health", PREFIX + "/docs", PREFIX + "/openapi.json"}
        try:
            if accounted:
                op = operation_lookup.get((request.method, request.url.path))
                if op is None:
                    if request.url.path in paths:
                        raise APIError(405, 40501, "此接口不支持该请求方法")
                    raise APIError(404, 40401, "该接口尚未开放或不存在")
                policy = re.fullmatch(r"L([1-5])\(x([1-9][0-9]*)\)",op.reference_entry["level"] or "")
                level, units = (int(policy[1]),int(policy[2])) if policy else (1,1)
                reservation = await asyncio.to_thread(store.admit, request.headers.get("apiKey", ""), op.id,
                    reference_id=op.reference_entry["id"],level=level,default_units=units,
                    no_additional_charge=op.charge_policy == "no_additional_charge")
            response = await call_next(request)
            status = response.status_code
            if status >= 400 and not request.state.business_code:
                request.state.business_code = {401: 40101, 403: 40301, 404: 40401, 405: 40501,
                                               429: 42901, 503: 50302}.get(status, 40001)
        except APIError as exc:
            status = exc.status
            request.state.business_code = exc.code
            response = error_response(exc, trace)
        except asyncio.CancelledError:
            status = 499
            request.state.business_code = 49901
            raise
        except Exception:
            logger.exception("gateway request failed trace=%s", trace)
            request.state.business_code = 50302
            response = error_response(APIError(503, 50302, "平台服务暂不可用"), trace)
        finally:
            if accounted:
                try:
                    outcome = dict(trace_id=trace, reference_id=op.reference_entry["id"] if op else "unknown",
                                   upstream=op.upstream if op else "none", code=request.state.business_code,
                                   elapsed=time.monotonic() - started)
                    if reservation:
                        await asyncio.shield(asyncio.to_thread(store.finalize, reservation, status, outcome=outcome))
                    else:
                        await asyncio.shield(asyncio.to_thread(store.record_outcome, status, **outcome))
                except Exception:
                    logger.exception("request accounting unavailable trace=%s", trace)
                    response = error_response(APIError(503, 50302, "平台用量记录暂不可用"), trace)
        response.headers["X-Trace-ID"] = trace
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'")
        if settings.secure_cookie:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith(("/console-api", "/ops/", "/catalog", PREFIX)):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(APIError)
    async def api_error(request, error):
        request.state.business_code = error.code
        return error_response(error, request.state.trace_id)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        request.state.business_code = 40001
        return error_response(APIError(400, 40001, "请检查请求参数的格式、范围和必填字段"), request.state.trace_id)

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        status = error.status_code
        code = 40401 if status == 404 else 40501 if status == 405 else 40001
        request.state.business_code = code
        return error_response(APIError(status, code, "接口不存在" if status == 404 else "请求无法处理"), request.state.trace_id)

    @app.get("/catalog", include_in_schema=False)
    async def get_catalog():
        return decorate_catalog(catalog(), await asyncio.to_thread(runtime_status, settings.runtime_status_file))

    @app.get("/catalog/{operation_id}", include_in_schema=False)
    async def operation_detail(operation_id: str):
        result = catalog_detail(operation_id)
        if result is None:
            raise APIError(404, 40401, "接口不存在")
        return decorate_catalog(result, await asyncio.to_thread(runtime_status, settings.runtime_status_file))

    @app.get("/live", include_in_schema=False)
    async def live():
        return {"service": "fin-data-compat", "status": "ok"}

    def operator(request):
        supplied = request.headers.get("Authorization", "")
        if not settings.ops_token or not secrets.compare_digest(supplied, "Bearer " + settings.ops_token):
            raise APIError(401, 40101, "无效的运维凭证")

    @app.get("/ops/metrics", include_in_schema=False)
    async def metrics(request: Request):
        operator(request)
        text = await asyncio.to_thread(store.metrics)
        status = await asyncio.to_thread(runtime_status, settings.runtime_status_file)
        text += "# TYPE fin_data_collection_ready gauge\n"
        text += f"fin_data_collection_ready {int(status['status'] == 'ready')}\n"
        text += '# TYPE fin_data_collection_online gauge\n'
        text += f"fin_data_collection_online {int(status.get('worker_status') == 'online')}\n"
        text += "# TYPE fin_data_product_ready gauge\n# TYPE fin_data_product_last_success_seconds gauge\n"
        for op in catalog()["operations"]:
            item = status["products"].get(op["id"], {})
            text += f'fin_data_product_ready{{api="{op["id"]}"}} {int(item.get("status") == "ready")}\n'
            if isinstance(item.get("last_success"), (int, float)):
                text += f'fin_data_product_last_success_seconds{{api="{op["id"]}"}} {item["last_success"]}\n'
        return PlainTextResponse(text,
                                 media_type="text/plain; version=0.0.4")

    @app.get("/ops/readiness", include_in_schema=False)
    async def readiness(request: Request):
        operator(request)
        try:
            await asyncio.to_thread(store.readiness)
            database = "ok"
        except Exception:
            database = "unavailable"
        dependencies = await upstream.readiness()
        runtime = await asyncio.to_thread(runtime_status, settings.runtime_status_file)
        ready = database == "ok" and all(item.get("status") == "ok" for item in dependencies.values()) and runtime.get('worker_status') == 'online'
        required_data = {op.reference_entry['id'] for op in OPERATIONS if op.reference_entry['number'] <= 300 and op.reference_entry['number'] not in {3, 4, 186, 187}}
        missing_data = required_data - {key for key, item in runtime['products'].items() if item.get('status') == 'ready'}
        return JSONResponse({"service": "fin-data-compat", "status": "ready" if ready else "not_ready",
                             "data_status": 'complete' if runtime['status'] == 'ready' and not missing_data else 'partial',
                             "data_api_expected": len(required_data), "data_api_not_ready": len(missing_data),
                             "database": database, "dependencies": dependencies, "collection": runtime},
                            status_code=200 if ready else 503)

    @app.get("/ops/requests/{trace_id}", include_in_schema=False)
    async def diagnostic(trace_id: str, request: Request):
        operator(request)
        if not re.fullmatch(r"[a-f0-9]{32}", trace_id):
            raise APIError(400, 40001, "无效的请求标识")
        result = await asyncio.to_thread(store.diagnostic, trace_id)
        if result is None:
            raise APIError(404, 40401, "未找到请求记录")
        return result

    @app.get(PREFIX + "/health", include_in_schema=False)
    async def health():
        dependencies = await upstream.health()
        return {"code": 0, "message": "ok", "data": {"version": "1.0.0", "status": "ok" if all(value == "ok" for value in dependencies.values()) else "degraded", "dependencies": dependencies}}

    @app.get(PREFIX + "/openapi.json", include_in_schema=False)
    async def public_openapi():
        return app.openapi()

    @app.get(PREFIX + "/docs", include_in_schema=False)
    async def public_docs():
        return RedirectResponse("/docs", status_code=302)

    def register(op):
        async def run_query(payload, request):
            try:
                body = await upstream.query(op.upstream, op.source_path, source_params(op, payload),
                                            trace_id=request.state.trace_id)
            except TimeoutError as exc:
                raise APIError(503, 50302, "数据服务响应超时，请稍后重试") from exc
            return map_page(op, payload, body)

        if op.method == 'POST' and op.query_fields:
            async def endpoint(request: Request):
                if len(request.query_params.multi_items()) != len(set(request.query_params.keys())):
                    raise APIError(400, 40001, '查询参数不能重复')
                if set(request.query_params) - set(op.query_fields):
                    raise APIError(400, 40001, '包含未支持的查询参数')
                try:
                    body = await request.json()
                    if not isinstance(body, dict) or set(body).intersection(op.query_fields):
                        raise ValueError('query fields belong in the URL')
                    payload = op.request.model_validate({**body, **dict(request.query_params)})
                except (ValueError, UnicodeError) as exc:
                    raise APIError(400, 40001, '请按接口文档分别提供查询和正文参数') from exc
                return await run_query(payload, request)
        elif op.method == "POST":
            async def endpoint(payload: op.request, request: Request):
                if request.query_params:
                    raise APIError(400, 40001, '此接口参数应放在JSON正文中')
                return await run_query(payload, request)
        else:
            schema = op.request.model_json_schema()
            defs = schema.get("$defs", {})
            array_fields = set()
            for fname, fspec in schema.get("properties", {}).items():
                resolved = defs.get(fspec.get("$ref", "").rsplit("/", 1)[-1], fspec)
                branches = resolved.get("anyOf") or resolved.get("oneOf") or [resolved]
                if any(b.get("type") == "array" for b in branches if isinstance(b, dict)):
                    array_fields.add(fname)

            async def endpoint(request: Request):
                non_array_items = [k for k, _ in request.query_params.multi_items() if k not in array_fields]
                if len(non_array_items) != len(set(non_array_items)):
                    raise APIError(400, 40001, "查询参数不能重复")
                try:
                    qdict = dict(request.query_params)
                    for af in array_fields:
                        if af in request.query_params:
                            vals = request.query_params.getlist(af)
                            if len(vals) == 1 and "," in vals[0]:
                                vals = [v for v in vals[0].split(",") if v]
                            qdict[af] = vals
                    payload = op.request.model_validate(qdict)
                except ValueError as exc:
                    raise APIError(400, 40001, "请检查查询参数") from exc
                return await run_query(payload, request)
        kwargs = {}
        if op.method == "GET":
            schema = op.request.model_json_schema()
            kwargs["openapi_extra"] = {"parameters": [{"name": name, "in": "query", "required": name in schema.get("required", []), "schema": value} for name, value in schema["properties"].items()]}
        elif op.query_fields:
            schema = op.request.model_json_schema()
            body_schema = {**schema, 'properties': {k:v for k,v in schema['properties'].items() if k not in op.query_fields},
                           'required': [k for k in schema.get('required',[]) if k not in op.query_fields]}
            kwargs['openapi_extra'] = {'parameters': [{'name': name, 'in': 'query',
                'required': name in schema.get('required', []), 'schema': schema['properties'][name]}
                for name in op.query_fields], 'requestBody': {'required': True,
                'content': {'application/json': {'schema': body_schema}}}}
        repeated=sum(other.id==op.id for other in OPERATIONS)>1
        public_id=op.id+'_'+op.reference_entry['id'].replace('-','_') if repeated else op.id
        app.add_api_route(PREFIX + op.path, endpoint, methods=[op.method], name=op.id,
                         operation_id=public_id, summary=op.name, description=op.description,
                         tags=[op.category], response_model=op.response, response_model_exclude_none=True,
                         responses={400: {"description": "40001 参数错误"}, 401: {"description": "40101 apiKey 无效"},
                                    403: {"description": "40301 无权访问"}, 404: {"description": "40402 对象不存在"},
                                    429: {"description": "42901 限流 / 42902 配额耗尽"},
                                    503: {"description": "50301 产品窗口未就绪 / 50302 依赖不可用"}}, **kwargs)

    for op in OPERATIONS:
        register(op)

    original_openapi = app.openapi

    def documented_openapi():
        result = original_openapi()
        result.setdefault("components", {}).setdefault("securitySchemes", {})["ApiKeyAuth"] = {"type": "apiKey", "in": "header", "name": "apiKey"}
        for op in OPERATIONS:
            item = result["paths"][PREFIX + op.path][op.method.lower()]
            item["security"] = [{"ApiKeyAuth": []}]
            item["x-data-source"] = op.upstream
            item["x-mapping-version"] = MAPPING_VERSION
            item["x-coverage"] = op.coverage
            item["x-reference-id"] = op.reference_entry["id"]
            item["x-reference-operation-id"] = op.id
            item["x-category-path"] = op.reference_entry["categoryPath"]
            item["x-charge-policy"] = op.charge_policy
            sample = example_for(op) or {}
            accepted = set(op.request.model_fields)
            sample = {key: value for key, value in sample.items() if key in accepted}
            item["x-request-example"] = sample
            if op.method == "POST":
                body = {key: value for key, value in sample.items() if key not in op.query_fields}
                content = item.get("requestBody", {}).get("content", {}).get("application/json")
                if content is not None:
                    content["example"] = body
            for parameter in item.get("parameters") or []:
                if parameter["name"] in sample and (op.method == "GET" or parameter["name"] in op.query_fields):
                    parameter["example"] = sample[parameter["name"]]
        result["servers"] = [{"url": settings.public_origin.rstrip("/")}]
        return result

    app.openapi = documented_openapi

    async def portal_session(request, *, write=False):
        result = await asyncio.to_thread(store.session, request.cookies.get("compat_session", ""))
        if write:
            csrf = request.headers.get("X-CSRF-Token", "")
            origin = request.headers.get("Origin")
            if not secrets.compare_digest(result["csrf_token"], csrf) or (origin and origin != settings.public_origin.rstrip("/")):
                raise APIError(403, 40301, "请刷新页面后重试")
        return result

    @app.get("/console-api/login", include_in_schema=False)
    async def login(return_to: str = "/console"):
        if not settings.client_secret:
            raise APIError(503, 50302, "登录服务尚未配置")
        if not return_to.startswith("/console") or return_to.startswith("//") or "\\" in return_to or len(return_to) > 200:
            raise APIError(400, 40001, "无效的登录返回地址")
        browser, state, verifier = await asyncio.to_thread(store.login_flow, return_to)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = urlencode({"client_id": settings.client_id, "redirect_uri": settings.redirect_uri,
                           "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        response = RedirectResponse(settings.sso_origin.rstrip("/") + "/data-platform/authorize?" + query, status_code=302)
        response.set_cookie("compat_login", browser, max_age=600, httponly=True, secure=settings.secure_cookie, samesite="lax", path="/console-api")
        return response

    @app.get("/console-api/callback", include_in_schema=False)
    async def callback(request: Request, code: str, state: str):
        if len(code) > 256 or len(state) > 256:
            raise APIError(400, 40001, "无效的登录回调")
        flow = await asyncio.to_thread(store.consume_flow, request.cookies.get("compat_login", ""), state)
        identity = await upstream.exchange(code, flow["verifier"])
        if identity.get("issuer") != settings.sso_origin.rstrip("/"):
            raise APIError(503, 50302, "登录身份来源不匹配")
        token = await asyncio.to_thread(store.create_session, identity)
        response = RedirectResponse(flow["return_to"], status_code=302)
        response.set_cookie("compat_session", token, max_age=settings.session_seconds, httponly=True,
                            secure=settings.secure_cookie, samesite="lax", path="/")
        response.delete_cookie("compat_login", path="/console-api")
        return response

    @app.get("/console-api/session", include_in_schema=False)
    async def session(request: Request):
        return await portal_session(request)

    @app.get("/console-api/keys", include_in_schema=False)
    async def keys(request: Request):
        identity = await portal_session(request)
        return {"items": await asyncio.to_thread(store.list_keys, identity["user"]["id"])}

    @app.post("/console-api/keys", include_in_schema=False)
    async def create_key(body: KeyCreate, request: Request):
        identity = await portal_session(request, write=True)
        return await asyncio.to_thread(store.create_key, identity["user"]["id"], body.name)

    @app.post("/console-api/keys/{key_id}/rotate", include_in_schema=False)
    async def rotate_key(key_id: str, body: KeyRotate, request: Request):
        identity = await portal_session(request, write=True)
        return await asyncio.to_thread(store.rotate_key, identity["user"]["id"], key_id, body.grace_hours)

    @app.delete("/console-api/keys/{key_id}", include_in_schema=False)
    async def revoke_key(key_id: str, request: Request):
        identity = await portal_session(request, write=True)
        await asyncio.to_thread(store.revoke_key, identity["user"]["id"], key_id)
        return {"ok": True}

    @app.get("/console-api/usage", include_in_schema=False)
    async def usage(request: Request):
        identity = await portal_session(request)
        return await asyncio.to_thread(store.usage, identity["user"]["id"])

    @app.post("/console-api/logout", include_in_schema=False)
    async def logout(request: Request):
        await portal_session(request, write=True)
        await asyncio.to_thread(store.logout, request.cookies.get("compat_session", ""))
        response = JSONResponse({"ok": True})
        response.delete_cookie("compat_session", path="/")
        return response

    if settings.web_dist:
        root = Path(settings.web_dist).resolve()

        @app.get("/{path:path}", include_in_schema=False)
        async def static_site(path: str):
            if path.startswith(("api/", "console-api/")):
                raise APIError(404, 40401, "接口不存在")
            requested = (root / path).resolve()
            if not requested.is_relative_to(root):
                raise APIError(404, 40401, "页面不存在")
            file = requested if requested.is_file() else root / "index.html"
            if not file.is_file():
                raise APIError(404, 40401, "页面尚未构建")
            return FileResponse(file)

    # Add last so browser preflight is handled outside API-key admission.
    # Portal sessions and CSRF remain same-origin and do not use CORS cookies.
    app.add_middleware(CORSMiddleware, allow_origins=list(settings.allowed_cors_origins),
                       allow_credentials=False, allow_methods=["GET", "POST", "OPTIONS"],
                       allow_headers=["apiKey", "Content-Type"],
                       expose_headers=["X-Trace-ID", "Retry-After"])
    return app


app = create_app()

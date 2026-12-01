"""InvstBot app assembly: routes, extension points, /api/v1 aliases, CORS, client contracts."""
from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import APIRouter
from fastapi.testclient import TestClient

from app import config
from app.api_versioning import V1_ALIASES, to_legacy_path, to_v1_path
from app.main import build_app

SERVICE = Path(__file__).resolve().parents[1]
REPO = SERVICE.parents[1]
WEB_SRC = REPO / "apps" / "mybot-web" / "src"
MOBILE_SRC = REPO / "apps" / "invstbot-mobile" / "src"
# Files documenting upstream fin_data /api/v1 paths, not calls to this API.
WEB_NON_CLIENT_FILES = {
    "features/automations/lib/workflowContract.js",
    "features/automations/data/dataInterfaces.js",
    "lib/demoSession.js",
}


def _route_paths(app) -> list[str]:
    paths = []
    for route in app.router.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is not None:
            paths.extend(ctx.path for ctx in contexts())
        elif getattr(route, "path", None):
            paths.append(route.path)
    return paths


def _template_regex(path: str) -> re.Pattern:
    return re.compile("^" + re.sub(
        r"\{[^}:]+(:path)?\}", lambda m: ".+" if m.group(1) else "[^/]+", path,
    ) + "$")


class InvstBotAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = build_app()
        cls.client = TestClient(cls.app)

    def test_app_mounts_only_invstbot_routes(self):
        paths = set(_route_paths(self.app))
        self.assertEqual(self.app.title, "InvstBot API")
        for path in (
            "/api/mybots",
            "/api/connectors/catalog",
            "/api/user/llm",
            "/api/search",
            "/api/admin/factors",
            "/api/admin/fund-strategy-policy",
            "/api/admin/index-files",
        ):
            self.assertIn(path, paths)
        for path in ("/api/chat", "/api/holdings", "/api/strategies", "/ext/v1/pick"):
            self.assertNotIn(path, paths)
        self.assertEqual(self.client.get("/api/chat/status").status_code, 404)

    def test_service_imports_nothing_from_myfund(self):
        offenders = []
        for path in (p for d in ("app", "invstbot_api", "scripts", "tests") for p in (SERVICE / d).rglob("*.py")):
            if path == Path(__file__).resolve():
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"^\s*(from|import)\s+myfund_legacy\b", text, re.M) or "../myfund" in text:
                offenders.append(path.relative_to(SERVICE).as_posix())
        self.assertEqual(offenders, [])

    def test_deployment_unit_entrypoint_builds_the_invstbot_app(self):
        import importlib.util

        asgi = SERVICE / "invstbot_api" / "asgi.py"
        spec = importlib.util.spec_from_file_location("invstbot_api_asgi", asgi)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.app.title, "InvstBot API")
        self.assertEqual(set(_route_paths(module.app)), set(_route_paths(self.app)))

    def test_extra_routes_mount_before_the_spa_fallback(self):
        router = APIRouter()
        router.get("/extra/ping")(lambda: {"pong": True})
        app = build_app(extra_routes=((router, "/api"),), extra_cors_origins=("https://extra.example",))
        paths = _route_paths(app)
        self.assertLess(paths.index("/api/extra/ping"), paths.index("/{full_path:path}"))
        client = TestClient(app)
        self.assertEqual(client.get("/api/extra/ping").json(), {"pong": True})
        allowed = client.options("/api/mybots", headers={
            "Origin": "https://extra.example", "Access-Control-Request-Method": "GET",
        })
        self.assertEqual(allowed.headers.get("access-control-allow-origin"), "https://extra.example")

    def test_cors_allows_invstbot_origins_only(self):
        def preflight(origin):
            return self.client.options("/api/mybots", headers={
                "Origin": origin, "Access-Control-Request-Method": "GET",
            })

        allowed = preflight("https://invstbot.com")
        self.assertEqual(allowed.headers.get("access-control-allow-origin"), "https://invstbot.com")
        if config.MYFUND_PUBLIC_BASE_URL not in config.CORS_ORIGINS:
            denied = preflight(config.MYFUND_PUBLIC_BASE_URL)
            self.assertIsNone(denied.headers.get("access-control-allow-origin"))

    def test_cors_origins_prefer_invstbot_env_name(self):
        with patch.dict("os.environ", {
            "INVSTBOT_CORS_ORIGINS": "https://a.example", "MYFUND_CORS_ORIGINS": "https://b.example",
        }):
            self.assertEqual(config.invstbot_env("CORS_ORIGINS"), "https://a.example")
        with patch.dict("os.environ", {"MYFUND_CORS_ORIGINS": "https://b.example"}):
            import os
            os.environ.pop("INVSTBOT_CORS_ORIGINS", None)
            self.assertEqual(config.invstbot_env("CORS_ORIGINS"), "https://b.example")


class ApiV1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(build_app())

    def test_path_mapping_round_trips(self):
        cases = {
            "/api/v1/bots": "/api/mybots",
            "/api/v1/bots/7/runs": "/api/mybots/7/runs",
            "/api/v1/micro-apps/3/runtime": "/api/mybot/micro-apps/3/runtime",
            "/api/v1/bot-search": "/api/mybot-search",
            "/api/v1/user/llm/providers": "/api/user/llm/providers",
            "/api/v1/routines/9/runs": "/api/automations/9/runs",
            "/api/v1/hooks/routines/rh_x": "/api/hooks/routines/rh_x",
        }
        for v1, legacy in cases.items():
            with self.subTest(v1=v1):
                self.assertEqual(to_legacy_path(v1), legacy)
                self.assertEqual(to_v1_path(legacy), v1)
        self.assertIsNone(to_legacy_path("/api/v1/expert/calls"))
        self.assertIsNone(to_legacy_path("/api/v1/automations/5/cancel"))
        self.assertIsNone(to_legacy_path("/api/v1/admin/users"))
        self.assertIsNone(to_v1_path("/api/admin/users"))

    def test_v1_requests_reach_the_legacy_handlers(self):
        v1 = self.client.get("/api/v1/bots")
        legacy = self.client.get("/api/mybots")
        self.assertEqual(v1.status_code, legacy.status_code)
        self.assertEqual(v1.json(), legacy.json())
        self.assertEqual(v1.headers.get("x-invstbot-api-version"), "1")
        self.assertIsNone(legacy.headers.get("x-invstbot-api-version"))
        health = self.client.get("/api/v1/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], self.client.get("/api/health").json()["status"])

    def test_unlisted_v1_paths_are_not_aliased(self):
        response = self.client.get("/api/v1/admin/users")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.headers.get("x-invstbot-api-version"), "1")

    def test_native_v1_routes_still_resolve(self):
        response = self.client.post("/api/v1/automations/0/cancel")
        self.assertNotEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/api/v1/expert/calls/missing").status_code, 404)

    def test_v1_openapi_is_the_public_surface_only(self):
        schema = self.client.get("/api/v1/openapi.json").json()
        self.assertEqual(schema["info"]["title"], "InvstBot API")
        paths = set(schema["paths"])
        self.assertIn("/api/v1/bots", paths)
        self.assertIn("/api/v1/user/llm/providers", paths)
        self.assertTrue(all(path.startswith("/api/v1/") for path in paths))
        self.assertFalse([path for path in paths if "/admin" in path])
        names = {path.split("/")[3] for path in paths}
        self.assertLessEqual(names - {"automations"}, set(V1_ALIASES))


_CALL = re.compile(r"""['"`](/api/[^'"`?\s]*)""")


def _client_calls(src: Path, skip: set[str] = frozenset()) -> dict[str, str]:
    calls: dict[str, str] = {}
    for path in src.rglob("*"):
        rel = path.relative_to(src).as_posix()
        if path.suffix not in {".js", ".jsx", ".ts", ".tsx"} or ".test." in path.name or rel in skip:
            continue
        for match in _CALL.finditer(path.read_text(encoding="utf-8")):
            call = re.sub(r"\$\{[^{}]*\}", "x", match.group(1)).split("$")[0].rstrip("/")
            calls.setdefault(call, rel)
    return calls


def _standalone_server():
    routes = _route_paths(build_app())
    route_res = [_template_regex(route) for route in routes]
    samples = [re.sub(r"\{[^}]+\}", "x", route) for route in routes]

    def served(call: str) -> bool:
        if any(rx.match(call) or rx.match(call + "/x") for rx in route_res):
            return True
        call_rx = re.compile("^" + re.sub(r"(?<=/)x(?=/|$)", "[^/]+", re.escape(call).replace(r"\/", "/")) + "(/.*)?$")
        return any(call_rx.match(sample) for sample in samples)

    return served


class WebContractTests(unittest.TestCase):
    """InvstBot web must only call routes the InvstBot app serves."""

    def test_web_api_calls_are_served_by_the_invstbot_app(self):
        if not WEB_SRC.is_dir():
            self.skipTest("apps/mybot-web not present")
        calls = _client_calls(WEB_SRC, WEB_NON_CLIENT_FILES)
        served = _standalone_server()
        missing = {
            call: rel for call, rel in sorted(calls.items())
            if not served(call)
        }
        self.assertEqual(missing, {}, "InvstBot web calls a route the InvstBot app does not serve")


class MobileContractTests(unittest.TestCase):
    """The mobile app speaks only public /api/v1."""

    def test_mobile_calls_are_v1_and_served_by_the_invstbot_app(self):
        if not MOBILE_SRC.is_dir():
            self.skipTest("apps/invstbot-mobile not present")
        calls = _client_calls(MOBILE_SRC)
        self.assertIn("/api/v1/bots/x/runs/x/stream", calls)
        self.assertIn("/api/v1/bots/push/device", calls)
        legacy = {call: to_legacy_path(call) for call in calls}
        self.assertEqual({call: rel for call, rel in calls.items() if legacy[call] is None}, {},
                         "mobile calls a path outside the v1 contract")
        served = _standalone_server()
        self.assertEqual({call: calls[call] for call, path in sorted(legacy.items()) if not served(path)}, {},
                         "mobile calls a v1 path the InvstBot app does not serve")


if __name__ == "__main__":
    unittest.main()

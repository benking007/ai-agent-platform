"""Fail-closed checks for the two-file micro research artifact.

Generated JavaScript is never executed by Python/Node. The optional functional
check runs only inside an opaque-origin, network-denied Chromium iframe. The
runner is this trusted module, launched with a scrubbed environment and timeout.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import sys
from html.parser import HTMLParser
from typing import Any

MAX_FILE_BYTES = 256 * 1024
MAX_PACKAGE_BYTES = 384 * 1024
MAX_SCRIPT_ELEMENTS = 128
ALLOWED_FILES = frozenset({"manifest.json", "index.html"})
ALLOWED_PERMISSIONS = frozenset({"quote", "basic_analysis", "web_read", "mcp_read"})
CSP = ("default-src 'none'; style-src 'unsafe-inline'; "
       "img-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; "
       "form-action 'none'; base-uri 'none'; script-src-attr 'none'")
DESIGN_GUIDE = """Use a white background, #F31549 brand primary and #cf103d links;
font-family: \"Noto Serif SC\", \"Songti SC\", STSong, Georgia, serif. Body text
at least 14px (prefer 16px), clear heading hierarchy, readable contrast, visible
keyboard focus. Buttons and inputs have accessible names and at least 32px touch
height. Mark primary buttons data-primary. Make the page adapt at 360px and
960px without horizontal overflow. Include semantic headings and explicit
loading/empty/error states. All CSS/JS must be inline in index.html; no external
resources, navigation, forms, popups, eval, workers, storage, or parent DOM access.
Data only through invstbotMicro.quote({symbol,market}) or
invstbotMicro.basicAnalysis({symbol,market}); request(method,params) also exists.
Quote and analysis are read-only, public data. Optional web_read/mcp_read use only
invstbotMicro.webRead({url}) / invstbotMicro.mcp({server,tool,arguments});
never fetch externally from the iframe. Never request watchlists/holdings.
"""


class MicroPolicyError(ValueError):
    """A generated operation or artifact is outside the P0 capability boundary."""


def package_fingerprint(files: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        data = files[name].encode("utf-8")
        digest.update(name.encode("ascii") + b"\0" + str(len(data)).encode("ascii") + b"\0" + data)
    return digest.hexdigest()


def _fail(reason: str) -> None:
    raise MicroPolicyError(reason)


class _Document(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.errors: list[str] = []
        self.has_html = False
        self.has_body = False
        self.title = False
        self.script_count = 0
        self.scripts: list[str] = []
        self._script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attrs_dict = {k.lower(): v or "" for k, v in attrs}
        if len(attrs_dict) != len(attrs):
            self.errors.append("duplicate_html_attributes")
        self.has_html |= tag == "html"
        self.has_body |= tag == "body"
        self.title |= tag == "title"
        if tag in {"iframe", "frame", "frameset", "object", "embed", "base", "link", "form", "portal", "svg", "math"}:
            self.errors.append("unsupported_element:" + tag)
        if tag == "script":
            self.script_count += 1
            if attrs_dict.get("type", "").lower() not in {"", "text/javascript", "application/javascript"}:
                self.errors.append("unsupported_script_type")
            self._script = True
        if tag == "meta" and ("http-equiv" in attrs_dict):
            self.errors.append("generated_http_equiv_forbidden")
        for key, value in attrs_dict.items():
            if key.startswith("on"):
                self.errors.append("inline_event_attribute_forbidden")
            if key in {"src", "srcset", "href", "action", "formaction", "poster", "data", "background", "ping", "xlink:href"}:
                if not (tag == "img" and key == "src" and re.match(r"^data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+$", value)):
                    self.errors.append("external_or_navigation_attribute:" + key)
            if key in {"srcdoc", "target", "download"}:
                self.errors.append("navigation_attribute_forbidden:" + key)
        style = attrs_dict.get("style", "")
        if re.search(r"url\s*\(|@import|expression\s*\(", style, re.I):
            self.errors.append("external_css_forbidden")

    def handle_endtag(self, tag: str):
        if tag == "script":
            self._script = False

    def handle_data(self, data: str):
        if self._script:
            self.scripts.append(data)


# These are policy checks, not a replacement for the iframe/CSP/browser sandbox.
# Static denial helps the model repair mistakes instead of silently hitting CSP.
_DENIED_SCRIPT = re.compile(
    r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|(?:webkit|moz)?RTCPeerConnection|"
    r"RTC(?:IceGatherer|IceTransport|DtlsTransport|SctpTransport|QuicTransport)|Worker|SharedWorker|ServiceWorker|"
    r"eval|(?-i:Function)|importScripts|localStorage|sessionStorage|indexedDB|sendBeacon)\b|"
    r"\bimport\s*(?:\(|[\"'{*])|\b(?:parent|top|opener)\s*(?:\.|\[)|"
    r"\blocation\s*(?:\.|\[|=)|\bdocument\s*\.\s*(?:cookie|domain)|"
    r"\bwindow\s*\.\s*open\b|\b(?:setTimeout|setInterval)\s*\(\s*['\"]",
    re.I,
)


def validate_package(files: dict[str, str]) -> dict[str, Any]:
    if set(files) != ALLOWED_FILES:
        _fail("package_requires_only_manifest_json_and_index_html")
    total = 0
    for name, content in files.items():
        if not isinstance(content, str) or "\x00" in content:
            _fail("text_utf8_required:" + name)
        try:
            size = len(content.encode("utf-8"))
        except UnicodeError:
            _fail("text_utf8_required:" + name)
        if size > MAX_FILE_BYTES:
            _fail("file_quota_exceeded:" + name)
        total += size
    if total > MAX_PACKAGE_BYTES:
        _fail("package_quota_exceeded")
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    _fail("duplicate_manifest_key")
                result[key] = value
            return result
        manifest = json.loads(files["manifest.json"], object_pairs_hook=unique,
                              parse_constant=lambda _: _fail("nonfinite_manifest_value"))
    except (json.JSONDecodeError, RecursionError):
        _fail("invalid_manifest_json")
    if not isinstance(manifest, dict):
        _fail("manifest_object_required")
    allowed = {"schema_version", "title", "summary", "entry", "layout", "permissions"}
    if set(manifest) - allowed:
        _fail("manifest_unknown_or_server_owned_fields")
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        _fail("unsupported_schema_version")
    for key, limit in (("title", 80), ("summary", 400)):
        value = manifest.get(key, "")
        if not isinstance(value, str) or (key == "title" and not value.strip()) or len(value) > limit:
            _fail("invalid_manifest_" + key)
    if manifest.get("entry") != "index.html":
        _fail("entry_must_be_index_html")
    permissions = manifest.get("permissions")
    if (not isinstance(permissions, list) or len(permissions) > 4
            or any(not isinstance(p, str) or p not in ALLOWED_PERMISSIONS for p in permissions)
            or len(set(permissions)) != len(permissions)):
        _fail("permission_not_allowed")
    layout = manifest.get("layout", {"mode": "adaptive"})
    if layout == "adaptive":
        layout = {"mode": "adaptive"}
    if not isinstance(layout, dict) or set(layout) - {"mode", "preferred_size"} or layout.get("mode") != "adaptive":
        _fail("layout_must_be_adaptive")
    size = layout.get("preferred_size")
    if size is not None:
        if (not isinstance(size, dict) or set(size) != {"width", "height"}
                or any(type(v) is not int or not 300 <= v <= 1600 for v in size.values())):
            _fail("invalid_preferred_size")
    manifest["layout"] = layout
    doc = _Document()
    try:
        doc.feed(files["index.html"])
        doc.close()
    except (ValueError, RecursionError):
        _fail("invalid_html")
    if not doc.has_html or not doc.has_body or not doc.title:
        doc.errors.append("html_body_and_title_required")
    if doc.script_count > MAX_SCRIPT_ELEMENTS:
        doc.errors.append("script_element_limit_128")
    if re.search(r"url\s*\(|@import|expression\s*\(", files["index.html"], re.I):
        doc.errors.append("external_css_forbidden")
    if _DENIED_SCRIPT.search("\n".join(doc.scripts)):
        doc.errors.append("script_capability_forbidden")
    if doc.errors:
        _fail(";".join(dict.fromkeys(doc.errors))[:1200])
    return {"manifest": manifest, "html": files["index.html"], "fingerprint": package_fingerprint(files)}


def validate_assertions(assertions: Any) -> list[dict[str, Any]]:
    if assertions is None:
        return []
    if not isinstance(assertions, list) or len(assertions) > 20:
        _fail("assertions_limit_20")
    result = []
    for item in assertions:
        if not isinstance(item, dict) or set(item) - {"selector", "text_contains", "visible", "min_count", "max_count"}:
            _fail("invalid_assertion")
        selector = item.get("selector")
        if not isinstance(selector, str) or not selector.strip() or len(selector) > 200:
            _fail("invalid_assertion_selector")
        for key in ("min_count", "max_count"):
            if key in item and (type(item[key]) is not int or not 0 <= item[key] <= 100):
                _fail("invalid_assertion_count")
        if "visible" in item and type(item["visible"]) is not bool:
            _fail("invalid_assertion_visibility")
        if "text_contains" in item and (not isinstance(item["text_contains"], str) or len(item["text_contains"]) > 200):
            _fail("invalid_assertion_text")
        result.append(item)
    return result


# Fixed, deterministic public-data fixtures. QA is a smoke/DOM check, not live
# market-data acceptance. Exposed through exactly the same methods as runtime.
PUBLIC_DATA_FIXTURES = {
    "quote": {"instrument": {"symbol": "600036", "market": "CN", "name": "招商银行", "currency": "CNY"},
              "quote": {"price": 40.10, "change_pct": 1.2, "currency": "CNY", "as_of": "2026-11-04T10:00:00+08:00", "available": True}},
    "basic_analysis": {"status": "ok", "instrument": {"symbol": "600036", "market": "CN", "name": "招商银行"},
                       "modules": {"fundamentals": {"status": "ok", "metrics": [{"key": "revenue", "label": "营业收入", "value": 100, "unit": "亿元"}]},
                                   "valuation": {"status": "ok", "metrics": [{"key": "pe_ttm", "label": "市盈率", "value": 7.5, "unit": "倍"}]}}},
    "web_read": {"title": "Public test page", "text": "Read-only public website fixture", "url": "https://example.com/", "truncated": False, "read_only": True},
    "mcp_read": {"server": "fixture", "tool": "search", "content": [{"type": "text", "text": "Read-only MCP fixture"}], "read_only": True},
}


def _mock_bridge(permissions: list[str]) -> str:
    fixture_json = json.dumps(PUBLIC_DATA_FIXTURES, ensure_ascii=False).replace("<", "\\u003c")
    permission_json = json.dumps(permissions)
    return "(()=>{const data=" + fixture_json + ";const permissions=" + permission_json + """;
for (const key of ['RTCPeerConnection','webkitRTCPeerConnection','mozRTCPeerConnection',
    'RTCIceGatherer','RTCIceTransport','RTCDtlsTransport','RTCSctpTransport','RTCQuicTransport']) {
  const disabled={value:undefined,writable:false,configurable:false};
  Object.defineProperty(window,key,disabled);
  for(let prototype=Object.getPrototypeOf(window);prototype;prototype=Object.getPrototypeOf(prototype)) {
    if(Object.hasOwn(prototype,key)) Object.defineProperty(prototype,key,disabled);
  }
}
const reportError=console.error.bind(console);
const object=value=>value!==null && typeof value==='object' && !Array.isArray(value);
const fields=(value,allowed)=>object(value) && Object.keys(value).every(key=>allowed.includes(key));
const mcpId=value=>typeof value==='string' && /^[a-z0-9_.-]{1,80}$/i.test(value);
const normalize=method=>method==='basicAnalysis'?'basic_analysis':method==='webRead'?'web_read':method==='mcp'?'mcp_read':method;
const fail=(code)=>{reportError(code);throw new Error(code);};
const request=async(method,params)=>{
  method=normalize(method);
  if(!permissions.includes(method)||!Object.hasOwn(data,method)) fail('micro_data_permission_denied');
  const result=structuredClone(data[method]);
  if(method==='quote'||method==='basic_analysis'){
    if(!fields(params,['symbol','market'])||typeof params.symbol!=='string'||!/^[a-z0-9.:-]{1,32}$/i.test(params.symbol)||
        (params.market!==undefined&&!['CN','HK','US'].includes(params.market))) fail('micro_data_invalid_stock_params');
    const market=params.market||'CN', symbol=params.symbol.toUpperCase();
    const currency={CN:'CNY',HK:'HKD',US:'USD'}[market];
    const name=result.instrument.market===market&&result.instrument.symbol===symbol?result.instrument.name:symbol;
    result.instrument={...result.instrument,market,symbol,name,currency};
    if(method==='quote') result.quote.currency=currency;
    return result;
  }
  if(method==='web_read'){
    if(!fields(params,['url','selector','wait_ms'])||typeof params.url!=='string'||
        (params.selector!==undefined&&(typeof params.selector!=='string'||params.selector.length>200))||
        (params.wait_ms!==undefined&&(!Number.isInteger(params.wait_ms)||params.wait_ms<0||params.wait_ms>3000))) fail('micro_data_invalid_web_params');
    let url;
    try {url=new URL(params.url);} catch {fail('micro_data_invalid_web_params');}
    if(!['http:','https:'].includes(url.protocol)||url.username||url.password||url.hash||url.href.length>2048||
        !['','80','443'].includes(url.port)) fail('micro_data_invalid_web_params');
    return {...result,url:url.href};
  }
  if(!fields(params,['action','server','tool','arguments'])) fail('micro_data_invalid_mcp_params');
  const action=params.action||'call';
  if(!['list','call'].includes(action)||
      (params.arguments!==undefined&&!object(params.arguments))||
      (params.server&&!mcpId(params.server))||
      (action==='call'&&(!mcpId(params.server)||!mcpId(params.tool)))) fail('micro_data_invalid_mcp_params');
  let jsonSize;
  try {jsonSize=JSON.stringify(params).length;} catch {fail('micro_data_invalid_mcp_params');}
  if(jsonSize>16384) fail('micro_data_invalid_mcp_params');
  if(action==='list') return params.server?{server:params.server,tools:[]}:{servers:[]};
  return {...result,server:params.server,tool:params.tool};
};
Object.defineProperty(window,'invstbotMicro',{value:Object.freeze({request,quote:p=>request('quote',p),basicAnalysis:p=>request('basic_analysis',p),webRead:p=>request('web_read',p),mcp:p=>request('mcp_read',p)}),writable:false,configurable:false});
document.currentScript?.remove();
})();"""


async def _qa_srcdoc(page, html: str, permissions: list[str]) -> str:
    # Match the runtime's inert parsing and hashed scripts, including when HTML
    # parsing normalizes script text. No generated code runs in the host page.
    marker = secrets.token_hex(24)
    document = await page.evaluate(r"""({html, bootstrap, marker, limit}) => {
      const doc = new DOMParser().parseFromString(html, 'text/html');
      const scripts = [...doc.querySelectorAll('script')];
      if (scripts.length > limit) return null;
      const guard = "if (Object.getOwnPropertyDescriptor(window, 'invstbotMicro')?.configurable !== false) throw new Error('Research panel script is outside its sandbox.');";
      for (const script of scripts) {
        const original = script.textContent;
        const strict = /^(?:\s|\/\/[^\r\n]*(?:\r?\n|$)|\/\*[\s\S]*?\*\/)*(['"])use strict\1(?=\s*(?:;|[\r\n]|$))/.test(original);
        script.textContent = (strict ? "'use strict';\n" : '') + guard + '\n' + original;
      }
      const csp = doc.createElement('meta');
      csp.httpEquiv = 'Content-Security-Policy';
      csp.content = marker;
      const bridge = doc.createElement('script');
      bridge.textContent = bootstrap;
      doc.head.prepend(csp, bridge);
      return {html: '<!doctype html>' + doc.documentElement.outerHTML,
        sources: [...new Set([bridge, ...scripts].map(script => script.textContent))]};
    }""", {"html": html, "bootstrap": f"/* {secrets.token_hex(24)} */\n" + _mock_bridge(permissions),
           "marker": marker, "limit": MAX_SCRIPT_ELEMENTS})
    if document is None:
        _fail("script_element_limit_128")
    hashes = [
        "'sha256-" + base64.b64encode(hashlib.sha256(source.encode("utf-8")).digest()).decode("ascii") + "'"
        for source in document["sources"]
    ]
    return document["html"].replace(marker, CSP + "; script-src " + " ".join(hashes), 1)


async def _browser_check(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return {"ok": False, "errors": ["browser_runner_unavailable:install_playwright_and_chromium"]}
    errors: list[str] = []
    checks: list[dict[str, Any]] = []
    console_errors: list[str] = []
    try:
        async with async_playwright() as pw:
            browser = await launch_micro_browser(pw)
            context = None
            try:
                context = await browser.new_context(offline=True, service_workers="block", accept_downloads=False)
                await context.route("**/*", lambda route: route.abort("blockedbyclient"))
                page = await context.new_page()
                page.set_default_timeout(2500)
                def collect_error(message):
                    if len(console_errors) < 10: console_errors.append(str(message)[:300])
                page.on("pageerror", collect_error)
                page.on("console", lambda msg: collect_error(msg.text) if msg.type == "error" else None)
                page.on("dialog", lambda dialog: dialog.dismiss())
                await page.set_content('<!doctype html><html><body style="margin:0"><iframe id="panel" sandbox="allow-scripts" style="display:block;width:100%;height:900px;border:0"></iframe></body></html>')
                srcdoc = await _qa_srcdoc(page, payload["html"], payload.get("permissions", []))
                await page.locator("#panel").evaluate("(node,html)=>node.srcdoc=html", srcdoc)
                await page.wait_for_timeout(400)
                frame = page.frames[-1]
                for width in ([960, 360] if payload.get("mode") == "visual_qa" else [960]):
                    await page.set_viewport_size({"width": width, "height": 900})
                    await page.wait_for_timeout(100)
                    dom = await frame.evaluate("""() => {
                      const visible=el=>{const r=el.getBoundingClientRect();const s=getComputedStyle(el);return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none'};
                      const name=el=>el.getAttribute('aria-label')||el.getAttribute('title')||el.innerText||el.value||'';
                      const interactive=[...document.querySelectorAll('button,input:not([type=hidden]),select,textarea,[role=button]')].filter(visible);
                      return {text:(document.body?.innerText||'').trim().slice(0,300), headings:document.querySelectorAll('h1,h2,h3,[role=heading]').length,
                        overflow: Math.max(document.documentElement.scrollWidth,document.body?.scrollWidth||0)>innerWidth+2,
                        bodyFont:parseFloat(getComputedStyle(document.body).fontSize),
                        unnamed:interactive.filter(el=>{if(el.matches('input,select,textarea'))return !(el.getAttribute('aria-label')||el.getAttribute('aria-labelledby')||el.labels?.length);return !name(el).trim()}).length,
                        undersized:interactive.filter(el=>el.getBoundingClientRect().height<31).length,
                        primaries:[...document.querySelectorAll('[data-primary]')].filter(visible).map(el=>getComputedStyle(el).backgroundColor),
                        busy:document.querySelectorAll('[aria-busy=true]').length};
                    }""")
                    checks.append({"viewport": width, **dom})
                    if len(dom["text"]) < 4:
                        errors.append(f"blank_panel:{width}")
                    if payload.get("mode") == "visual_qa":
                        if not dom["headings"]: errors.append(f"semantic_heading_required:{width}")
                        if dom["overflow"]: errors.append(f"horizontal_overflow:{width}")
                        if dom["bodyFont"] < 14: errors.append(f"body_font_below_14px:{width}")
                        if dom["unnamed"]: errors.append(f"interactive_accessible_name_required:{width}")
                        if dom["undersized"]: errors.append(f"interactive_height_below_32px:{width}")
                        if any(color not in {"rgb(243, 21, 73)", "rgb(216, 14, 61)"} for color in dom["primaries"]):
                            errors.append(f"primary_brand_color_mismatch:{width}")
                for assertion in payload.get("assertions", []):
                    locator = frame.locator(assertion["selector"])
                    count = await locator.count()
                    if count < assertion.get("min_count", 1) or count > assertion.get("max_count", 100):
                        errors.append("assertion_count:" + assertion["selector"])
                    if "visible" in assertion and (not count or await locator.first.is_visible() != assertion["visible"]):
                        errors.append("assertion_visibility:" + assertion["selector"])
                    if "text_contains" in assertion and (not count or assertion["text_contains"] not in await locator.first.inner_text()):
                        errors.append("assertion_text:" + assertion["selector"])
                if console_errors:
                    errors.append("browser_console_or_script_error")
            finally:
                try:
                    if context is not None:
                        await context.close()
                finally:
                    await browser.close()
    except Exception as exc:
        # Do not return tracebacks, environment paths or arbitrary browser stderr.
        errors.append("browser_check_failed:" + type(exc).__name__)
    return {"ok": not errors, "errors": errors[:30], "checks": checks, "console_errors": console_errors[:10], "data_mode": "deterministic_public_fixture"}


def browser_ws_endpoint() -> str | None:
    """Read deployment-owned Playwright endpoint, never any request parameter."""
    from urllib.parse import parse_qsl, urlsplit
    endpoint = os.getenv("MYBOT_MICRO_BROWSER_WS", "").strip()
    if not endpoint:
        return None
    try:
        parsed = urlsplit(endpoint)
        _port = parsed.port
    except ValueError:
        raise MicroPolicyError("configured_browser_endpoint_invalid") from None
    if (len(endpoint) > 2048 or any(ord(char) < 33 for char in endpoint)
            or parsed.scheme not in {"ws", "wss"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None or parsed.fragment
            or any(key == "launch-options" for key, _ in parse_qsl(parsed.query))):
        raise MicroPolicyError("configured_browser_endpoint_invalid")
    if parsed.scheme == "ws" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise MicroPolicyError("remote_browser_requires_wss")
    return endpoint


async def launch_micro_browser(playwright, *, env: dict | None = None):
    """Connect a dedicated nonroot worker or launch a native-sandboxed browser.

    Playwright's run-server otherwise defaults to a sandbox-disabled launch. A
    fixed launch-options header enforces the native sandbox for that protocol.
    Never connect_over_cdp/reuse a signed-in browser or an existing context.
    """
    args = ["--disable-background-networking", "--disable-component-update",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
    endpoint = browser_ws_endpoint()
    if endpoint:
        return await playwright.chromium.connect(endpoint, timeout=8000,
            headers={"x-playwright-launch-options": json.dumps({"chromiumSandbox": True, "headless": True, "args": args})})
    if sys.platform.startswith("linux") and os.geteuid() == 0:
        raise MicroPolicyError("qa_unavailable:chromium_requires_nonroot_sandbox")
    kwargs = {"headless": True, "chromium_sandbox": True, "args": args}
    if env is not None: kwargs["env"] = env
    return await playwright.chromium.launch(**kwargs)


def browser_preflight() -> dict[str, Any]:
    """Check installed runtime prerequisites, without launching a browser.

    This is a cost gate, not an assertion that sandboxed Chromium can launch.
    Actual launch/DOM failures still fail closed during artifact self tests.
    """
    try:
        endpoint = browser_ws_endpoint()
    except MicroPolicyError:
        return {"ok": False, "reason": "configured_browser_endpoint_invalid"}
    if endpoint:
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            return {"ok": False, "reason": "playwright_not_installed"}
        return {"ok": True, "reason": "dedicated_browser_worker_configured"}
    if sys.platform.startswith("linux") and os.geteuid() == 0:
        return {"ok": False, "reason": "chromium_requires_nonroot_sandbox"}
    try:
        import pathlib
        import importlib.util
        spec = importlib.util.find_spec("playwright")
        if spec is None or not spec.origin:
            return {"ok": False, "reason": "playwright_not_installed"}
        package_dir = pathlib.Path(spec.origin).parent
        catalog = json.loads((package_dir / "driver" / "package" / "browsers.json").read_text())
        configured = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "")
        if configured == "0":
            cache = package_dir / "driver" / "package" / ".local-browsers"
        elif configured:
            cache = pathlib.Path(configured).expanduser()
        elif sys.platform == "darwin":
            cache = pathlib.Path.home() / "Library" / "Caches" / "ms-playwright"
        elif sys.platform == "win32":
            cache = pathlib.Path(os.getenv("LOCALAPPDATA", str(pathlib.Path.home() / "AppData" / "Local"))) / "ms-playwright"
        else:
            cache = pathlib.Path(os.getenv("XDG_CACHE_HOME", str(pathlib.Path.home() / ".cache"))) / "ms-playwright"
        shells = [entry for entry in catalog["browsers"] if entry["name"] == "chromium-headless-shell"]
        if not shells:
            return {"ok": False, "reason": "chromium_manifest_unavailable"}
        revision = str(shells[0]["revision"])
        directory = cache / ("chromium_headless_shell-" + revision)
        binaries = [directory / "chrome-linux" / "headless_shell", directory / "chrome-headless-shell-linux64" / "chrome-headless-shell",
                    directory / "chrome-mac-arm64" / "headless_shell", directory / "chrome-mac" / "headless_shell",
                    directory / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell", directory / "chrome-headless-shell-mac-x64" / "chrome-headless-shell",
                    directory / "chrome-win" / "headless_shell.exe", directory / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"]
        if not any(binary.is_file() for binary in binaries):
            return {"ok": False, "reason": "chromium_not_installed"}
        return {"ok": True, "reason": "prerequisites_present"}
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        return {"ok": False, "reason": "browser_runtime_unavailable"}


async def run_browser_check(html: str, *, mode: str, assertions: list[dict] | None = None, permissions: list[str] | None = None, timeout: float = 25) -> dict[str, Any]:
    """Run the fixed trusted QA worker. Never run a generated test script."""
    assertions = validate_assertions(assertions)
    if permissions is None: permissions = []
    if not isinstance(permissions, list) or any(p not in ALLOWED_PERMISSIONS for p in permissions):
        _fail("permission_not_allowed")
    env = {"PATH": os.defpath, "PYTHONIOENCODING": "utf-8", "PYTHONNOUSERSITE": "1"}
    # Browser locations are deployment configuration, never model input.
    for key in ("HOME", "PLAYWRIGHT_BROWSERS_PATH", "MYBOT_MICRO_BROWSER_WS", "SYSTEMROOT", "WINDIR", "TMPDIR"):
        if os.getenv(key): env[key] = os.environ[key]
    import pathlib
    package_root = str(pathlib.Path(__file__).resolve().parents[1])
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.micro_research_validation", "--browser-runner",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=package_root, env=env, start_new_session=True,
        )
        raw = json.dumps({"html": html, "mode": mode, "assertions": assertions, "permissions": permissions}, ensure_ascii=False).encode("utf-8")
        stdout, _ = await asyncio.wait_for(proc.communicate(raw), timeout)
        if proc.returncode or len(stdout) > 100_000:
            return {"ok": False, "errors": ["browser_runner_failed"]}
        result = json.loads(stdout)
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            raise ValueError("invalid runner result")
        return result
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        return {"ok": False, "errors": ["browser_runner_timeout"]}
    except (OSError, ValueError):
        return {"ok": False, "errors": ["browser_runner_unavailable"]}
    finally:
        if proc is not None and proc.returncode is None:
            import signal
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            await proc.wait()


if __name__ == "__main__" and sys.argv[1:] == ["--browser-runner"]:
    try:
        payload = json.loads(sys.stdin.buffer.read(MAX_FILE_BYTES * 6 + 32000))
        if not isinstance(payload, dict) or not isinstance(payload.get("html"), str) or len(payload["html"].encode()) > MAX_FILE_BYTES:
            raise ValueError("invalid payload")
        payload["assertions"] = validate_assertions(payload.get("assertions"))
        result = asyncio.run(asyncio.wait_for(_browser_check(payload), 20))
    except Exception as exc:
        result = {"ok": False, "errors": ["browser_runner_failed:" + type(exc).__name__]}
    print(json.dumps(result, ensure_ascii=False))

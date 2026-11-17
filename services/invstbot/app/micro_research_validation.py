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
from typing import Any, Callable

MAX_FILE_BYTES = 256 * 1024
MAX_PACKAGE_BYTES = 384 * 1024
MAX_SCRIPT_ELEMENTS = 128
SCREENSHOT_VIEWPORTS = (("desktop", 960, 720), ("narrow", 360, 640))
MAX_SCREENSHOT_BYTES = 1024 * 1024
MAX_CAPTURE_BYTES = 2 * MAX_SCREENSHOT_BYTES
MAX_CAPTURE_OUTPUT_BYTES = 4 * MAX_CAPTURE_BYTES // 3 + 16_000
MAX_ACTION_ASSERTIONS = 4
ASSERTION_ACTIONS = ("click", "fill", "select", "press")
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
        self.scripts: list[tuple[int, str]] = []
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
            self.scripts.append((self.getpos()[0], data))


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
# Members of these objects reach browser capabilities, e.g. window.top or
# navigator.sendBeacon; members of any other object are ordinary data.
_GLOBAL_OBJECTS = frozenset({"window", "self", "globalThis", "frames", "document", "navigator", "defaultView"})
_DECLARATIONS = frozenset({"let", "const", "var", "function", "class"})
_REGEX_KEYWORDS = frozenset({"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "yield", "await"})
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_MAX_CAPABILITY_HITS = 3


def _word_before(code, index: int) -> tuple[str, int]:
    """The identifier ending before index (skipping spaces) and its start."""
    end = index
    while end > 0 and code[end - 1].isspace():
        end -= 1
    start = end
    while start > 0 and (code[start - 1].isalnum() or code[start - 1] in "_$"):
        start -= 1
    return "".join(code[start:end]), start


def _char_before(code, index: int) -> str:
    index -= 1
    while index >= 0 and code[index].isspace():
        index -= 1
    return code[index] if index >= 0 else ""


def _code_view(source: str) -> tuple[str, list[tuple[int, str]]]:
    """Blank comment, string, template and regex literal bodies, keeping offsets.

    Quote delimiters and template ``${}`` expressions stay visible. Returns the
    blanked code and (offset, body) of each quoted string.
    """
    out = list(source)
    strings: list[tuple[int, str]] = []
    n = len(source)

    def blank(start: int, end: int) -> None:
        for k in range(start, min(end, n)):
            if out[k] != "\n":
                out[k] = " "

    def template(i: int) -> int:
        start = i
        while i < n:
            c = source[i]
            if c == "\\":
                i += 2
            elif c == "`":
                blank(start, i)
                return i + 1
            elif c == "$" and source.startswith("{", i + 1):
                blank(start, i)
                i = code(i + 2, True)
                start = i
            else:
                i += 1
        blank(start, n)
        return n

    def code(i: int, in_expression: bool) -> int:
        depth = 0
        while i < n:
            c = source[i]
            if source.startswith("//", i):
                end = source.find("\n", i)
                end = n if end < 0 else end
                blank(i, end)
                i = end
            elif source.startswith("/*", i):
                end = source.find("*/", i + 2)
                end = n if end < 0 else end + 2
                blank(i, end)
                i = end
            elif c in "'\"":
                j = i + 1
                while j < n and source[j] != c and source[j] != "\n":
                    j += 2 if source[j] == "\\" else 1
                strings.append((i, source[i + 1:min(j, n)]))
                blank(i + 1, j)
                i = j + 1
            elif c == "`":
                i = template(i + 1)
            elif c == "/":
                previous = _char_before(out, i)
                word, _ = _word_before(out, i)
                if previous and (previous.isalnum() or previous in "_$)]") and word not in _REGEX_KEYWORDS:
                    i += 1
                    continue
                j, in_class = i + 1, False
                while j < n and source[j] != "\n":
                    if source[j] == "\\":
                        j += 2
                        continue
                    if source[j] == "[":
                        in_class = True
                    elif source[j] == "]":
                        in_class = False
                    elif source[j] == "/" and not in_class:
                        break
                    j += 1
                blank(i + 1, j)
                i = j + 1
            else:
                if in_expression and c == "{":
                    depth += 1
                elif in_expression and c == "}":
                    if not depth:
                        return i + 1
                    depth -= 1
                i += 1
        return n

    code(0, False)
    return "".join(out), strings


def _capability_hits(source: str, first_line: int) -> list[str]:
    """Static denials in executable code, with the HTML line of each hit.

    Comments and literal text are ignored, as is a member of a non-global object
    (``rect.top``, ``item.location``), a local declaration or an object key. The
    iframe sandbox and CSP still enforce the boundary for anything missed here.
    """
    try:
        view, strings = _code_view(source)
    except RecursionError:
        view, strings = source, []
    hits: list[str] = []

    def add(token: str, offset: int) -> None:
        token = re.sub(r"\s+", "", token)[:40]
        line = first_line + source.count("\n", 0, offset)
        hit = f"script_capability_forbidden:{token}@L{line}"
        if hit not in hits and len(hits) < _MAX_CAPABILITY_HITS:
            hits.append(hit)

    for match in _DENIED_SCRIPT.finditer(view):
        token = match.group(0)
        if _IDENT.match(token):
            previous = _char_before(view, match.start())
            if previous == ".":
                owner, _ = _word_before(view, view.rindex(".", 0, match.start()))
                if owner not in _GLOBAL_OBJECTS:
                    continue
            word, _ = _word_before(view, match.start())
            if word in _DECLARATIONS:
                continue
            rest = view[match.end():].lstrip()
            if previous in "{," and rest.startswith(":") and not rest.startswith("::"):
                continue
            if token.endswith("=") and view.startswith("=", match.end()):
                continue
        add(token, match.start())
    for offset, body in strings:
        # obj['fetch'] reaches the same capability as obj.fetch.
        if not _IDENT.fullmatch(body) or _char_before(view, offset) != "[":
            continue
        owner, _ = _word_before(view, view.rindex("[", 0, offset))
        if owner in _GLOBAL_OBJECTS and _DENIED_SCRIPT.fullmatch(body):
            add(f"{owner}['{body}']", offset)
    return hits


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
    for line, script in doc.scripts:
        doc.errors.extend(_capability_hits(script, line))
    if doc.errors:
        _fail(";".join(dict.fromkeys(doc.errors))[:1200])
    return {"manifest": manifest, "html": files["index.html"], "fingerprint": package_fingerprint(files)}


def validate_assertions(assertions: Any) -> list[dict[str, Any]]:
    if assertions is None:
        return []
    if not isinstance(assertions, list) or len(assertions) > 20:
        _fail("assertions_limit_20")
    result = []
    actions = 0
    for item in assertions:
        if not isinstance(item, dict) or set(item) - {"selector", "text_contains", "visible", "min_count", "max_count", "after"}:
            _fail("invalid_assertion")
        selector = item.get("selector")
        if not isinstance(selector, str) or not selector.strip() or len(selector) > 200:
            _fail("invalid_assertion_selector")
        for key in ("min_count", "max_count"):
            if key in item and (type(item[key]) is not int or not 0 <= item[key] <= 100):
                _fail("invalid_assertion_count")
        if item.get("min_count", 0) > item.get("max_count", 100):
            _fail("invalid_assertion_count")
        if "visible" in item and type(item["visible"]) is not bool:
            _fail("invalid_assertion_visibility")
        if "text_contains" in item and (not isinstance(item["text_contains"], str) or len(item["text_contains"]) > 200):
            _fail("invalid_assertion_text")
        if "after" in item:
            actions += 1
            if actions > MAX_ACTION_ASSERTIONS:
                _fail(f"assertion_action_limit_{MAX_ACTION_ASSERTIONS}")
            _validate_assertion_action(item)
        result.append(item)
    return result


def _validate_assertion_action(item: dict[str, Any]) -> None:
    after = item["after"]
    if not isinstance(after, dict) or set(after) - {"action", "selector", "value"}:
        _fail("invalid_assertion_action")
    action = after.get("action")
    if action not in ASSERTION_ACTIONS:
        _fail("invalid_assertion_action")
    selector = after.get("selector")
    if not isinstance(selector, str) or not selector.strip() or len(selector) > 200:
        _fail("invalid_assertion_action_selector")
    value = after.get("value")
    if action == "click" and "value" in after:
        _fail("invalid_assertion_action_value")
    if action in ("fill", "select") and (not isinstance(value, str) or len(value) > 200):
        _fail("invalid_assertion_action_value")
    if action == "press" and value != "Enter":
        _fail("invalid_assertion_action_value")
    if "text_contains" in item and not item["text_contains"].strip():
        _fail("invalid_assertion_text")
    if not {"text_contains", "visible", "min_count", "max_count"}.intersection(item):
        _fail("assertion_action_postcondition_required")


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


def _mock_bridge(permissions: list[str], request_marker: str, *, scenario: str = "normal", trace_marker: str = "") -> str:
    fixture_json = json.dumps(PUBLIC_DATA_FIXTURES, ensure_ascii=False).replace("<", "\\u003c")
    permission_json = json.dumps(permissions)
    return ("(()=>{const data=" + fixture_json + ";const permissions=" + permission_json +
            ";const requestMarker=" + json.dumps(request_marker) + ";const scenario=" + json.dumps(scenario) +
            ";const traceMarker=" + json.dumps(trace_marker) + """;
for (const key of ['RTCPeerConnection','webkitRTCPeerConnection','mozRTCPeerConnection',
    'RTCIceGatherer','RTCIceTransport','RTCDtlsTransport','RTCSctpTransport','RTCQuicTransport']) {
  const disabled={value:undefined,writable:false,configurable:false};
  Object.defineProperty(window,key,disabled);
  for(let prototype=Object.getPrototypeOf(window);prototype;prototype=Object.getPrototypeOf(prototype)) {
    if(Object.hasOwn(prototype,key)) Object.defineProperty(prototype,key,disabled);
  }
}
const reportError=console.error.bind(console);
const reportRequest=console.debug.bind(console);
const object=value=>value!==null && typeof value==='object' && !Array.isArray(value);
const fields=(value,allowed)=>object(value) && Object.keys(value).every(key=>allowed.includes(key));
const mcpId=value=>typeof value==='string' && /^[a-z0-9_.-]{1,80}$/i.test(value);
const normalize=method=>method==='basicAnalysis'?'basic_analysis':method==='webRead'?'web_read':method==='mcp'?'mcp_read':method;
const fail=(code)=>{reportError(code);throw new Error(code);};
const lookup=(method,params)=>{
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
let pending=0;
let requests=0;
const request=async(method,params)=>{
  if(pending>=4 || requests>=30) fail('micro_data_request_limit');
  const result=lookup(method,params);
  pending++;requests++;
  try {
    await new Promise(resolve=>setTimeout(resolve,scenario==='slow'?800:40));
    if(scenario==='upstream_error'){
      if(traceMarker) reportRequest(traceMarker+JSON.stringify({method:normalize(method),params,error:'upstream_unavailable'}));
      throw new Error('upstream_unavailable');
    }
    if(traceMarker && (normalize(method)==='quote'||normalize(method)==='basic_analysis')){
      // Values vary with identity and request count, making a hard-coded price
      // or a refresh that never updates its result observable.
      const identity=String(params.symbol||'');
      const seed=[...identity].reduce((total,char,index)=>total+char.charCodeAt(0)*(index+1),0);
      if(normalize(method)==='quote') result.quote.price=Number((17+(seed%700)/10+requests*.37).toFixed(2));
      else result.modules.valuation.metrics[0].value=Number((3+(seed%200)/10+requests*.11).toFixed(2));
    }
    if(scenario==='empty'){
      if(normalize(method)==='quote') result.quote=null;
      if(normalize(method)==='basic_analysis') result.modules={};
      if(normalize(method)==='web_read') result.text='';
      if(normalize(method)==='mcp_read') result.content=[];
    }
    if(scenario==='missing'){
      if(normalize(method)==='quote'){delete result.quote.price;delete result.quote.change_pct;}
      if(normalize(method)==='basic_analysis'){
        delete result.modules.fundamentals.metrics[0].value;
        delete result.modules.valuation.metrics[0].value;
      }
      if(normalize(method)==='web_read'){delete result.text;delete result.title;}
      if(normalize(method)==='mcp_read') result.content=[{type:'text'}];
    }
    reportRequest(requestMarker);
    if(traceMarker) reportRequest(traceMarker+JSON.stringify({method:normalize(method),params,result}));
    return result;
  } finally {pending--;}
};
Object.defineProperty(window,'invstbotMicro',{value:Object.freeze({request,quote:p=>request('quote',p),basicAnalysis:p=>request('basic_analysis',p),webRead:p=>request('web_read',p),mcp:p=>request('mcp_read',p)}),writable:false,configurable:false});
document.currentScript?.remove();
})();""")


async def _qa_srcdoc(page, html: str, permissions: list[str], request_marker: str, *, scenario: str = "normal", trace_marker: str = "") -> str:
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
    }""", {"html": html, "bootstrap": _mock_bridge(permissions, request_marker, scenario=scenario, trace_marker=trace_marker),
           "marker": marker, "limit": MAX_SCRIPT_ELEMENTS})
    if document is None:
        _fail("script_element_limit_128")
    hashes = [
        "'sha256-" + base64.b64encode(hashlib.sha256(source.encode("utf-8")).digest()).decode("ascii") + "'"
        for source in document["sources"]
    ]
    return document["html"].replace(marker, CSP + "; script-src " + " ".join(hashes), 1)


MAX_DIAGNOSTICS = 20
MAX_DIAGNOSTIC_CHARS = 300


def _excerpt(value: Any, limit: int = 120) -> str:
    """One bounded line of page-derived text for the model's repair feedback."""
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(value))).strip()[:limit]


def _note(notes: list[str] | None, message: str) -> None:
    if notes is not None and len(notes) < MAX_DIAGNOSTICS:
        notes.append(_excerpt(message, MAX_DIAGNOSTIC_CHARS))


async def _assertion_errors(frame, assertion: dict, notes: list[str] | None = None) -> list[str]:
    selector = assertion["selector"]
    locator = frame.locator(selector)
    count = await locator.count()
    minimum = assertion.get("min_count", 0 if assertion.get("max_count") == 0 else 1)
    maximum = assertion.get("max_count", 100)
    errors = []
    if count < minimum or count > maximum:
        errors.append("assertion_count:" + selector)
        _note(notes, f"{selector}: matched {count} element(s), expected {minimum}..{maximum}")
    if "visible" in assertion:
        visible = count > 0 and await locator.first.is_visible()
        if visible != assertion["visible"]:
            errors.append("assertion_visibility:" + selector)
            _note(notes, f"{selector}: visible={str(visible).lower()}, expected {str(assertion['visible']).lower()}")
    if "text_contains" in assertion:
        text = await locator.first.inner_text(timeout=500) if count else None
        if text is None or assertion["text_contains"] not in text:
            errors.append("assertion_text:" + selector)
            actual = "no element matched" if text is None else f"actual text {_excerpt(text)!r}"
            _note(notes, f"{selector}: expected text containing {assertion['text_contains']!r}; {actual}")
    return errors


async def _interaction_errors(frame, assertion: dict, request_count: Callable[[], int],
                              notes: list[str] | None = None) -> list[str]:
    action = assertion["after"]
    locator = frame.locator(action["selector"])
    already_matched = not await _assertion_errors(frame, assertion)
    before_requests = request_count()
    try:
        if action["action"] == "click":
            await locator.click(timeout=1500)
        elif action["action"] == "fill":
            await locator.fill(action["value"], timeout=1500)
        elif action["action"] == "select":
            await locator.select_option(value=action["value"], timeout=1500)
        else:
            await locator.press(action["value"], timeout=1500)
    except Exception as exc:
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
        _note(notes, f"{action['action']} {action['selector']} failed: {type(exc).__name__} {first_line}")
        return ["interaction_failed:" + action["selector"]]

    # Allow the user-visible result to settle after an asynchronous data read.
    errors: list[str] = []
    attempt_notes: list[str] = []
    for attempt in range(10):
        attempt_notes = []
        errors = await _assertion_errors(frame, assertion, attempt_notes)
        if not errors and (not already_matched or request_count() > before_requests):
            return []
        if attempt < 9:
            await asyncio.sleep(0.1)
    if errors:
        for message in attempt_notes:
            _note(notes, f"after {action['action']} {action['selector']}: {message}")
        return errors
    _note(notes, f"{assertion['selector']}: the postcondition already held before {action['action']} {action['selector']} "
                 "and no new invstbotMicro read followed. The action must change the asserted result or trigger a new "
                 "data read (fill alone usually needs a following press Enter or click).")
    return ["interaction_outcome_unchanged:" + action["selector"]]


async def _browser_check(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError, async_playwright
    except ImportError:
        return {"ok": False, "errors": ["browser_runner_unavailable:install_playwright_and_chromium"]}
    errors: list[str] = []
    checks: list[dict[str, Any]] = []
    console_errors: list[str] = []
    diagnostics: list[str] = []
    try:
        async with async_playwright() as pw:
            browser = await launch_micro_browser(pw)
            context = None
            try:
                context = await browser.new_context(offline=True, service_workers="block", accept_downloads=False)
                await context.route("**/*", lambda route: route.abort("blockedbyclient"))
                page = await context.new_page()
                page.set_default_timeout(2500)
                request_marker = secrets.token_hex(24)
                completed_requests = 0

                def collect_error(message):
                    if len(console_errors) < 10: console_errors.append(str(message)[:300])

                def collect_console(message):
                    nonlocal completed_requests
                    if message.type == "debug" and message.text == request_marker:
                        completed_requests += 1
                    elif message.type == "error":
                        collect_error(message.text)

                page.on("pageerror", collect_error)
                page.on("console", collect_console)
                page.on("dialog", lambda dialog: dialog.dismiss())
                await page.set_content('<!doctype html><html><body style="margin:0"><iframe id="panel" sandbox="allow-scripts" style="display:block;width:100%;height:100vh;border:0"></iframe></body></html>')
                srcdoc = await _qa_srcdoc(page, payload["html"], payload.get("permissions", []), request_marker)
                visual = payload.get("mode") == "visual_qa"
                assertions = payload.get("assertions", [])
                sizes = [(960, 720), (360, 640)] if visual else [(960, 720)]
                for width, height in sizes:
                    await page.set_viewport_size({"width": width, "height": height})
                    await page.locator("#panel").evaluate("(node,html)=>node.srcdoc=html", srcdoc)
                    await page.wait_for_timeout(400)
                    frame = page.frames[-1]
                    for assertion in assertions:
                        if "after" in assertion:
                            errors.extend(await _interaction_errors(frame, assertion, lambda: completed_requests, diagnostics))
                        else:
                            errors.extend(await _assertion_errors(frame, assertion, diagnostics))
                    try:
                        await frame.locator('[aria-busy="true"]:visible').first.wait_for(state="hidden", timeout=1200)
                    except PlaywrightTimeoutError:
                        errors.append(f"loading_did_not_finish:{width}")
                    dom = await frame.evaluate("""() => {
                      const visible=el=>{const r=el.getBoundingClientRect();return r.width>0&&r.height>0&&el.checkVisibility({opacityProperty:true,visibilityProperty:true})};
                      const name=el=>el.getAttribute('aria-label')||el.getAttribute('title')||el.innerText||el.value||'';
                      const describe=el=>{let label=el.tagName.toLowerCase();if(el.id)label+='#'+el.id;
                        const classes=[...el.classList].slice(0,2);if(classes.length)label+='.'+classes.join('.');
                        const text=String(el.getAttribute('aria-label')||el.innerText||el.value||'').replace(/\\s+/g,' ').trim().slice(0,30);
                        return text?label+' "'+text+'"':label};
                      const interactive=[...document.querySelectorAll('button,input:not([type=hidden]),select,textarea,[role=button]')].filter(visible);
                      const unnamed=interactive.filter(el=>{if(el.matches('input,select,textarea'))return !(el.getAttribute('aria-label')||el.getAttribute('aria-labelledby')||el.labels?.length);return !name(el).trim()});
                      const undersized=interactive.filter(el=>el.getBoundingClientRect().height<31);
                      const primaries=[...document.querySelectorAll('[data-primary]')].filter(visible);
                      const overflow=Math.max(document.documentElement.scrollWidth,document.body?.scrollWidth||0)>innerWidth+2;
                      let wide=[];
                      if(overflow&&document.body){
                        wide=[...document.body.querySelectorAll('*')].slice(0,3000).filter(el=>{const r=el.getBoundingClientRect();return r.width>0&&r.right>innerWidth+2});
                        wide=wide.filter(el=>!wide.includes(el.parentElement));
                      }
                      return {text:document.body&&visible(document.body)?document.body.innerText.trim().slice(0,300):'',
                        headings:[...document.querySelectorAll('h1,h2,h3,[role=heading]')].filter(visible).length,
                        overflow,
                        bodyFont:parseFloat(getComputedStyle(document.body).fontSize),
                        unnamed:unnamed.length,
                        undersized:undersized.length,
                        primaries:primaries.map(el=>getComputedStyle(el).backgroundColor),
                        enabled:interactive.filter(el=>!el.matches(':disabled,[aria-disabled="true"],[readonly]')).length,
                        busy:document.querySelectorAll('[aria-busy=true]').length,
                        details:{
                          overflow:wide.slice(0,3).map(el=>describe(el)+' right='+Math.round(el.getBoundingClientRect().right)+'px'),
                          unnamed:unnamed.slice(0,3).map(describe),
                          undersized:undersized.slice(0,3).map(el=>describe(el)+' height='+Math.round(el.getBoundingClientRect().height)+'px'),
                          primaries:primaries.slice(0,5).map(el=>describe(el)+' background='+getComputedStyle(el).backgroundColor),
                          busy:[...document.querySelectorAll('[aria-busy=true]')].filter(visible).slice(0,3).map(describe)}};
                    }""")
                    details = dom.pop("details", {})
                    checks.append({"viewport": width, **dom})
                    if errors and errors[-1] == f"loading_did_not_finish:{width}":
                        _note(diagnostics, f"{width}px: still aria-busy after 1.6s: {', '.join(details.get('busy') or ['(element hidden)'])}")
                    if len(dom["text"]) < 4:
                        errors.append(f"blank_panel:{width}")
                        _note(diagnostics, f"{width}px: body shows fewer than 4 visible characters; render a title and loading state first")
                    if not visual and dom["enabled"] and not any("after" in assertion for assertion in assertions):
                        errors.append("interaction_assertion_required")
                        _note(diagnostics, "the page has enabled controls: submit an assertion with after:{action,selector} "
                                           "on every invstbot_test for a changed artifact, or leave a previous set to carry forward")
                    if visual:
                        if not dom["headings"]: errors.append(f"semantic_heading_required:{width}")
                        if dom["overflow"]:
                            errors.append(f"horizontal_overflow:{width}")
                            _note(diagnostics, f"{width}px: wider than the viewport: {', '.join(details.get('overflow') or ['(document)'])}")
                        if dom["bodyFont"] < 14: errors.append(f"body_font_below_14px:{width}")
                        if dom["unnamed"]:
                            errors.append(f"interactive_accessible_name_required:{width}")
                            _note(diagnostics, f"{width}px: controls without an accessible name: {', '.join(details.get('unnamed') or [])}")
                        if dom["undersized"]:
                            errors.append(f"interactive_height_below_32px:{width}")
                            _note(diagnostics, f"{width}px: controls under 32px tall (checkbox/radio/select included): "
                                               f"{', '.join(details.get('undersized') or [])}")
                        if any(color not in {"rgb(243, 21, 73)", "rgb(216, 14, 61)"} for color in dom["primaries"]):
                            errors.append(f"primary_brand_color_mismatch:{width}")
                            _note(diagnostics, f"{width}px: data-primary must be #F31549 or #D80E3D in every state: "
                                               f"{', '.join(details.get('primaries') or [])}")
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
    result = {"ok": not errors, "errors": errors[:30], "checks": checks, "console_errors": console_errors[:10],
              "data_mode": "deterministic_public_fixture"}
    if errors and diagnostics:
        result["diagnostics"] = diagnostics
    return result


async def _capture_browser_screenshots(payload: dict[str, Any]) -> dict[str, Any]:
    """Render only the isolated, mocked artifact; return bounded transient PNGs.

    This is screenshot collection, not a visual verdict. No DOM assertion can
    turn it into a passed visual review. The caller must discard image bodies
    after a dedicated multimodal request and persist only their hashes.
    """
    html_hash = hashlib.sha256(payload["html"].encode("utf-8")).hexdigest()
    unavailable = {"ok": False, "html_hash": html_hash, "screenshots": [],
                   "scope": "isolated_mock_screenshot", "data_mode": "deterministic_public_fixture"}
    try:
        from playwright.async_api import async_playwright
        screenshots = []
        total_bytes = 0
        async with async_playwright() as pw:
            browser = await launch_micro_browser(pw)
            context = None
            try:
                context = await browser.new_context(offline=True, service_workers="block", accept_downloads=False,
                                                    device_scale_factor=1)
                await context.route("**/*", lambda route: route.abort("blockedbyclient"))
                page = await context.new_page()
                page.set_default_timeout(2500)
                page.on("dialog", lambda dialog: dialog.dismiss())
                # No console/page error bodies leave this browser: application
                # code can put arbitrary content (including data URLs) in them.
                await page.set_content('<!doctype html><html><body style="margin:0"><iframe id="panel" sandbox="allow-scripts" style="display:block;width:100%;height:100vh;border:0"></iframe></body></html>')
                srcdoc = await _qa_srcdoc(page, payload["html"], payload.get("permissions", []), secrets.token_hex(24))
                for name, width, height in SCREENSHOT_VIEWPORTS:
                    await page.set_viewport_size({"width": width, "height": height})
                    await page.locator("#panel").evaluate("(node,html)=>node.srcdoc=html", srcdoc)
                    await page.wait_for_timeout(400)
                    frame = page.frames[-1]
                    try:
                        await frame.locator('[aria-busy="true"]:visible').first.wait_for(state="hidden", timeout=1200)
                    except Exception:
                        return {**unavailable, "errors": ["screenshot_loading_not_settled"]}
                    png = await page.screenshot(type="png", full_page=False, animations="disabled", timeout=4000)
                    total_bytes += len(png)
                    if not png or len(png) > MAX_SCREENSHOT_BYTES or total_bytes > MAX_CAPTURE_BYTES:
                        return {**unavailable, "errors": ["screenshot_byte_limit_exceeded"]}
                    screenshots.append({"name": name, "viewport": {"width": width, "height": height},
                                        "mime_type": "image/png", "sha256": hashlib.sha256(png).hexdigest(),
                                        "bytes": len(png), "data_base64": base64.b64encode(png).decode("ascii")})
            finally:
                try:
                    if context is not None:
                        await context.close()
                finally:
                    await browser.close()
        return {"ok": True, "html_hash": html_hash, "screenshots": screenshots,
                "scope": "isolated_mock_screenshot", "data_mode": "deterministic_public_fixture", "errors": []}
    except Exception:
        return {**unavailable, "errors": ["screenshot_browser_unavailable"]}


def _matching_requests(receipts, check):
    def matches(row):
        if row.get("method") != check["method"] or not isinstance(row.get("params"), dict):
            return False
        params = dict(row["params"])
        if row["method"] in {"quote", "basic_analysis"}:
            params["market"] = params.get("market", "CN")
            params["symbol"] = str(params.get("symbol", "")).upper()
        return all(params.get(key) == value for key, value in check["params"].items())
    return [row for row in receipts if matches(row)]


_NUMBER_TOKEN = re.compile(r"(?<![\d.,])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d.]|,\d)")


def _displays_number(text: str, value: int | float, decimals: int | None) -> bool:
    """A displayed number equals the fixture value; "100.00" shows 100."""
    if decimals is not None:
        expected = f"{value:.{decimals}f}"
        return re.search(r"(?<![\d.])" + re.escape(expected) + r"(?![\d.])", text) is not None
    import math
    return any(math.isclose(float(token.replace(",", "")), float(value), rel_tol=1e-9, abs_tol=1e-9)
               for token in _NUMBER_TOKEN.findall(text))


def _observed_requests(receipts) -> str:
    rows = [f"{row.get('method')} {json.dumps(row.get('params'), ensure_ascii=False, sort_keys=True)}"
            for row in receipts[:4] if isinstance(row, dict)]
    return "; ".join(rows) if rows else "none"


async def _business_check_errors(frame, check, receipts, notes: list[str] | None = None):
    kind = check["kind"]
    if kind == "request":
        found = len(_matching_requests(receipts, check))
        if found >= check["min_count"]:
            return []
        _note(notes, f"request {check['method']} {json.dumps(check['params'], ensure_ascii=False, sort_keys=True)}: "
                     f"observed {found}, need {check['min_count']}; observed requests: {_observed_requests(receipts)}")
        return ["data_request_not_observed"]
    if kind in {"text", "visible", "count"}:
        assertion = {key: value for key, value in check.items() if key in {
            "selector", "text_contains", "visible", "min_count", "max_count"}}
        return await _assertion_errors(frame, assertion, notes)
    locator = frame.locator(check["selector"])
    if kind == "ordered":
        count = await locator.count()
        if count < max(2, check["min_count"]):
            return ["ordered_rows_missing"]
        import math
        try:
            values = [float((await locator.nth(index).get_attribute(check["attribute"]) or "").replace(",", ""))
                      for index in range(min(count, 100))]
        except (TypeError, ValueError):
            return ["ordered_numeric_value_missing"]
        if not all(math.isfinite(value) for value in values) or len(set(values)) < 2:
            return ["ordered_values_not_distinct"]
        for index, value in enumerate(values):
            row = locator.nth(index)
            if not await row.is_visible():
                return ["ordered_row_not_visible"]
            numbers = re.findall(r"[-+]?\d+(?:\.\d+)?", (await row.inner_text(timeout=500)).replace(",", ""))
            if not any(float(number) == value for number in numbers):
                return ["ordered_value_not_displayed"]
        expected = sorted(values, reverse=check["order"] == "desc")
        return [] if values == expected else ["business_order_incorrect"]
    matching = _matching_requests(receipts, check)
    if not matching or not isinstance(matching[-1].get("result"), dict):
        _note(notes, f"data_value {check['method']} {json.dumps(check['params'], ensure_ascii=False, sort_keys=True)}: "
                     f"no successful matching request; observed requests: {_observed_requests(receipts)}")
        return ["data_binding_request_missing"]
    value = matching[-1]["result"]
    try:
        for key in check["field"].split("."):
            value = value[int(key)] if isinstance(value, list) else value[key]
    except (KeyError, IndexError, TypeError, ValueError):
        return ["fixture_field_unavailable"]
    if value is None or isinstance(value, (dict, list, bool)):
        return ["fixture_field_unavailable"]
    if not await locator.count() or not await locator.first.is_visible():
        _note(notes, f"{check['selector']}: data_value target is missing or hidden")
        return ["data_binding_target_missing"]
    text = (await locator.first.inner_text(timeout=500)).replace(",", "")
    if isinstance(value, (int, float)):
        matched = _displays_number(text, value, check.get("decimals"))
        expected = f"{value:.{check['decimals']}f}" if "decimals" in check else str(value)
    else:
        expected = str(value)
        matched = expected in text
    if matched:
        return []
    _note(notes, f"{check['selector']}: expected {check['field']}={expected} from the latest matching {check['method']} "
                 f"response (fixture values change per symbol and request); displayed text {_excerpt(text)!r}")
    return ["displayed_data_does_not_match_request"]


async def _business_browser_check(payload):
    """Execute the closed acceptance DSL in real, isolated Chromium contexts."""
    from .micro_research_requirements import (
        external_request_verified, request_source, validate_acceptance_suite, validate_verified_sources,
    )
    suite = validate_acceptance_suite(payload.get("suite"))
    verified_sources = validate_verified_sources(payload.get("verified_sources", []))
    results, observed_sources = [], []
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser = await launch_micro_browser(pw)
            try:
                for case in suite["cases"]:
                    context = await browser.new_context(offline=True, service_workers="block", accept_downloads=False)
                    errors, receipts, console_errors, notes = [], [], [], []
                    try:
                        await context.route("**/*", lambda route: route.abort("blockedbyclient"))
                        page = await context.new_page()
                        page.set_default_timeout(1500)
                        trace_marker = secrets.token_hex(24)

                        def console(message):
                            if message.type == "debug" and message.text.startswith(trace_marker):
                                try:
                                    row = json.loads(message.text[len(trace_marker):])
                                    if isinstance(row, dict) and len(receipts) < 30:
                                        receipts.append(row)
                                except (ValueError, TypeError):
                                    pass
                            elif message.type == "error" and len(console_errors) < 10:
                                console_errors.append("browser_console_error")
                                _note(notes, "console.error: " + _excerpt(message.text, 200)
                                      + " (handled failures should update the UI, not call console.error)")

                        def script_error(error):
                            if len(console_errors) < 10:
                                console_errors.append("browser_script_error")
                                _note(notes, "uncaught script error: " + _excerpt(error, 200))

                        page.on("console", console)
                        page.on("pageerror", script_error)
                        await page.set_viewport_size({"width": 960, "height": 720})
                        await page.set_content('<iframe id="panel" sandbox="allow-scripts" style="width:100%;height:100vh;border:0"></iframe>')
                        srcdoc = await _qa_srcdoc(page, payload["html"], payload.get("permissions", []),
                            secrets.token_hex(24), scenario=case["scenario"], trace_marker=trace_marker)
                        await page.locator("#panel").evaluate("(node,html)=>node.srcdoc=html", srcdoc)
                        await page.wait_for_timeout(80)
                        frame = page.frames[-1]
                        for check in case["checks"]:
                            if check["phase"] == "initial":
                                errors.extend(await _business_check_errors(frame, check, receipts, notes))
                        await page.wait_for_timeout(900 if case["scenario"] == "slow" else 120)
                        for action in case["actions"]:
                            target = frame.locator(action["selector"])
                            try:
                                if action["action"] == "click":
                                    await target.click(timeout=1500)
                                elif action["action"] == "fill":
                                    await target.fill(action["value"], timeout=1500)
                                elif action["action"] == "select":
                                    await target.select_option(value=action["value"], timeout=1500)
                                else:
                                    await target.press(action["value"], timeout=1500)
                            except Exception as exc:
                                _note(notes, f"action {action['action']} {action['selector']} failed in scenario "
                                             f"{case['scenario']}: {type(exc).__name__}")
                                raise
                            await page.wait_for_timeout(100)
                        settled = [check for check in case["checks"] if check["phase"] == "settled"]
                        remaining, settled_notes = [], []
                        for attempt in range(12):
                            remaining, settled_notes = [], []
                            for check in settled:
                                remaining.extend(await _business_check_errors(frame, check, receipts, settled_notes))
                            if not remaining:
                                break
                            if attempt < 11:
                                await page.wait_for_timeout(100)
                        errors.extend(remaining)
                        for message in settled_notes:
                            _note(notes, message)
                        errors.extend(console_errors)
                        for receipt in receipts:
                            method = receipt.get("method")
                            if method not in {"web_read", "mcp_read"}:
                                continue
                            params = receipt.get("params")
                            source = request_source(method, params)
                            if source is None:
                                continue
                            observed = {"method": method, "source": source}
                            if observed not in observed_sources:
                                observed_sources.append(observed)
                            if len(observed_sources) > 32 or not external_request_verified(method, params, verified_sources):
                                errors.append("external_source_not_verified")
                    except Exception as exc:
                        errors.append("business_browser_check_failed:" + type(exc).__name__)
                    finally:
                        await context.close()
                    row = {"id": case["id"], "description": case["description"], "scenario": case["scenario"],
                           "status": "failed" if errors else "passed", "errors": list(dict.fromkeys(errors))[:12]}
                    if errors and notes:
                        row["diagnostics"] = notes[:8]
                    results.append(row)
            finally:
                await browser.close()
    except Exception as exc:
        return {"ok": False, "results": results, "observed_sources": observed_sources[:32],
                "errors": ["business_browser_unavailable:" + type(exc).__name__]}
    return {"ok": all(row["status"] == "passed" for row in results) and bool(results),
            "results": results, "observed_sources": observed_sources[:32], "errors": [], "data_mode": "deterministic_public_fixture"}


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
    try:
        if endpoint:
            return await playwright.chromium.connect(endpoint, timeout=8000,
                headers={"x-playwright-launch-options": json.dumps({"chromiumSandbox": True, "headless": True, "args": args})})
        if sys.platform.startswith("linux") and os.geteuid() == 0:
            raise MicroPolicyError("qa_unavailable:chromium_requires_nonroot_sandbox")
        kwargs = {"headless": True, "chromium_sandbox": True, "args": args}
        if env is not None: kwargs["env"] = env
        return await playwright.chromium.launch(**kwargs)
    except (MicroPolicyError, asyncio.CancelledError):
        raise
    except Exception as exc:
        # Runner errors report only the class name; this one tells the pool
        # the runtime failed, not the generated page.
        raise BrowserLaunchError(type(exc).__name__) from None


class BrowserLaunchError(RuntimeError):
    pass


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
        problem = _playwright_import_problem()
        if problem:
            return {"ok": False, "reason": problem}
        return {"ok": True, "reason": "dedicated_browser_worker_configured"}
    if sys.platform.startswith("linux") and os.geteuid() == 0:
        return {"ok": False, "reason": "chromium_requires_nonroot_sandbox"}
    try:
        problem = _playwright_import_problem()
        if problem:
            return {"ok": False, "reason": problem}
        package_dir = _parent_playwright_dir()
        catalog = json.loads((package_dir / "driver" / "package" / "browsers.json").read_text())
        cache = playwright_browsers_dir(package_dir)
        shells = [entry for entry in catalog["browsers"] if entry["name"] == "chromium-headless-shell"]
        if not shells:
            return {"ok": False, "reason": "chromium_manifest_unavailable"}
        revision = str(shells[0]["revision"])
        directory = cache / ("chromium_headless_shell-" + revision)
        binaries = [directory / "chrome-linux" / "headless_shell", directory / "chrome-headless-shell-linux64" / "chrome-headless-shell",
                    directory / "chrome-mac-arm64" / "headless_shell", directory / "chrome-mac" / "headless_shell",
                    directory / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell", directory / "chrome-headless-shell-mac-x64" / "chrome-headless-shell",
                    directory / "chrome-win" / "headless_shell.exe", directory / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"]
        if not any(binary.is_file() and os.access(binary, os.X_OK) for binary in binaries):
            return {"ok": False, "reason": "chromium_not_installed", "browsers_path": str(cache)}
        return {"ok": True, "reason": "prerequisites_present", "browsers_path": str(cache)}
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        return {"ok": False, "reason": "browser_runtime_unavailable"}


_RUNNER_ENV_KEYS = ("HOME", "PLAYWRIGHT_BROWSERS_PATH", "MYBOT_MICRO_BROWSER_WS", "SYSTEMROOT", "WINDIR", "TMPDIR")


def browser_runner_env() -> dict[str, str]:
    """The scrubbed environment of the browser runner subprocess.

    User site-packages are disabled, so Playwright must be installed in the
    service interpreter's own environment (a virtualenv), not with pip --user.
    """
    env = {"PATH": os.defpath, "PYTHONIOENCODING": "utf-8", "PYTHONNOUSERSITE": "1"}
    # Browser locations are deployment configuration, never model input.
    for key in _RUNNER_ENV_KEYS:
        if os.getenv(key):
            env[key] = os.environ[key]
    return env


def _parent_playwright_dir():
    import importlib.util
    import pathlib
    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.origin:
        raise ImportError("playwright")
    return pathlib.Path(spec.origin).parent


def playwright_browsers_dir(package_dir=None):
    """Where the runner's Playwright looks for browsers, from the runner env."""
    import pathlib
    env = browser_runner_env()
    configured = env.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if configured == "0":
        return (package_dir or _parent_playwright_dir()) / "driver" / "package" / ".local-browsers"
    if configured:
        return pathlib.Path(configured).expanduser()
    home = pathlib.Path(env.get("HOME") or pathlib.Path.home())
    if sys.platform == "darwin":
        return home / "Library" / "Caches" / "ms-playwright"
    if sys.platform == "win32":
        return pathlib.Path(os.getenv("LOCALAPPDATA", str(home / "AppData" / "Local"))) / "ms-playwright"
    # XDG_CACHE_HOME is not passed to the runner, so its Playwright uses ~/.cache.
    return home / ".cache" / "ms-playwright"


# Only successes are cached so that installing Playwright takes effect without a restart.
_RUNNER_IMPORT_OK: set[tuple] = set()


def _playwright_import_problem() -> str | None:
    """Both this process (web_read) and the scrubbed runner must import Playwright."""
    import importlib.util
    import pathlib
    import subprocess
    if importlib.util.find_spec("playwright") is None:
        return "playwright_not_installed"
    env = browser_runner_env()
    key = (sys.executable, tuple(sorted(env.items())))
    if key in _RUNNER_IMPORT_OK:
        return None
    probe = "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('playwright') else 3)"
    try:
        completed = subprocess.run([sys.executable, "-c", probe], env=env,
                                   cwd=str(pathlib.Path(__file__).resolve().parents[1]),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=15)
    except (OSError, subprocess.SubprocessError):
        return "browser_runner_unavailable"
    if completed.returncode != 0:
        return "playwright_hidden_from_browser_runner"
    _RUNNER_IMPORT_OK.add(key)
    return None


async def run_browser_check(html: str, *, mode: str, assertions: list[dict] | None = None, permissions: list[str] | None = None, timeout: float = 25) -> dict[str, Any]:
    """Run the fixed trusted QA worker. Never run a generated test script."""
    assertions = validate_assertions(assertions)
    if permissions is None: permissions = []
    if not isinstance(permissions, list) or any(p not in ALLOWED_PERMISSIONS for p in permissions):
        _fail("permission_not_allowed")
    return await _run_browser_payload({"html": html, "mode": mode, "assertions": assertions, "permissions": permissions}, timeout)


async def run_business_acceptance(html: str, *, suite: dict, permissions: list[str], verified_sources: list[dict] | None = None, timeout: float = 95) -> dict:
    from .micro_research_requirements import validate_acceptance_suite, validate_verified_sources
    suite = validate_acceptance_suite(suite)
    verified_sources = validate_verified_sources([] if verified_sources is None else verified_sources)
    if not isinstance(permissions, list) or any(item not in ALLOWED_PERMISSIONS for item in permissions):
        _fail("permission_not_allowed")
    return await _run_browser_payload({"html": html, "mode": "business", "suite": suite,
                                      "permissions": permissions, "verified_sources": verified_sources}, timeout)


async def capture_screenshots(html: str, permissions: list[str] | None = None, *, timeout: float = 25) -> dict:
    """Capture fixed desktop/narrow PNGs through the same disposable worker."""
    permissions = [] if permissions is None else permissions
    if not isinstance(html, str) or not html.strip() or len(html.encode("utf-8")) > MAX_FILE_BYTES:
        _fail("invalid_screenshot_html")
    if not isinstance(permissions, list) or any(item not in ALLOWED_PERMISSIONS for item in permissions):
        _fail("permission_not_allowed")
    return await _run_browser_payload({"html": html, "mode": "screenshots", "permissions": permissions}, timeout,
                                      max_output_bytes=MAX_CAPTURE_OUTPUT_BYTES)


async def _run_browser_payload(payload: dict, timeout: float, *, max_output_bytes: int = 100_000) -> dict:
    from .micro_research_browser_pool import POOL, BrowserPoolError

    try:
        async with POOL.lease():
            result = await _spawn_browser_runner(payload, timeout, max_output_bytes=max_output_bytes)
    except BrowserPoolError as exc:
        return {"ok": False, "errors": [exc.code]}
    POOL.record(result)
    return result


async def _spawn_browser_runner(payload: dict, timeout: float, *, max_output_bytes: int) -> dict:
    env = browser_runner_env()
    import pathlib
    package_root = str(pathlib.Path(__file__).resolve().parents[1])
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.micro_research_validation", "--browser-runner",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=package_root, env=env, start_new_session=True,
        )
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        stdout, _ = await asyncio.wait_for(proc.communicate(raw), timeout)
        if proc.returncode or len(stdout) > max_output_bytes:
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
        permissions = payload.get("permissions", [])
        if not isinstance(permissions, list) or any(item not in ALLOWED_PERMISSIONS for item in permissions):
            raise ValueError("invalid permissions")
        if payload.get("mode") == "screenshots":
            result = asyncio.run(asyncio.wait_for(_capture_browser_screenshots(payload), 20))
        elif payload.get("mode") == "business":
            from .micro_research_requirements import validate_acceptance_suite, validate_verified_sources
            payload["suite"] = validate_acceptance_suite(payload.get("suite"))
            payload["verified_sources"] = validate_verified_sources(payload.get("verified_sources", []))
            result = asyncio.run(asyncio.wait_for(_business_browser_check(payload), 90))
        else:
            payload["assertions"] = validate_assertions(payload.get("assertions"))
            result = asyncio.run(asyncio.wait_for(_browser_check(payload), 20))
    except Exception as exc:
        result = {"ok": False, "errors": ["browser_runner_failed:" + type(exc).__name__]}
    print(json.dumps(result, ensure_ascii=False))

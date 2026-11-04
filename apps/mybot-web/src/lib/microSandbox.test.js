import assert from 'node:assert/strict';
import test from 'node:test';
import vm from 'node:vm';
import { buildMicroSrcDoc, createMicroQuota, MICRO_CSP, microRequestTimeout, microSession, nextSandboxFault, nextSandboxLoad, validateMicroRequest } from './microSandbox.js';

const session = 'a'.repeat(48);
const source = {};
const request = (method = 'quote', params = { symbol: '600036', market: 'CN' }, extra = {}) => ({ source, data: { type: 'invstbot:request', session, id: '1', method, params, ...extra } });

test('micro bridge binds the frame and session, and permits only declared public capabilities', () => {
  assert.deepEqual(validateMicroRequest(request(), source, session, ['quote']), { id: '1', method: 'quote', params: { symbol: '600036', market: 'CN' } });
  assert.equal(validateMicroRequest({ ...request(), source: {} }, source, session, ['quote']), null);
  assert.equal(validateMicroRequest(request('quote', { symbol: '600036' }, { session: 'stale' }), source, session, ['quote']), null);
  for (const method of ['portfolio', 'watchlist', 'invstbot_bash', 'constructor', 'toString', 'fetch']) assert.equal(validateMicroRequest(request(method), source, session, [method]), null);
  assert.equal(validateMicroRequest(request(), source, session, []), null);
  assert.equal(validateMicroRequest(request('quote', { symbol: '600036', user_id: 99 }), source, session, ['quote']), null);
  assert.equal(validateMicroRequest(request('quote', { symbol: '../private' }), source, session, ['quote']), null);
  assert.equal(validateMicroRequest(request('quote', { symbol: '600036', market: 'OTHER' }), source, session, ['quote']), null);
  assert.equal(validateMicroRequest(request('quote', { symbol: 'AAPL', market: 'US' }, { id: 'x'.repeat(1000) }), source, session, ['quote']), null);
  assert.equal(validateMicroRequest(request('basic_analysis', { symbol: '00700', market: 'HK' }), source, session, ['basic_analysis']).method, 'basicAnalysis');
  assert.equal(validateMicroRequest(request('quote', { symbol: 'BRK.B', market: 'US' }), source, session, ['quote']).params.symbol, 'BRK.B');
  assert.equal(validateMicroRequest(request('quote', { symbol: 'ABC:DEF' }), source, session, ['quote']).params.symbol, 'ABC:DEF');
  for (const symbol of ['^HSI', 'private_symbol', 'x'.repeat(33)]) assert.equal(validateMicroRequest(request('quote', { symbol }), source, session, ['quote']), null);
});

test('web and MCP stay inside typed permission checks rather than accepting arbitrary host fetches', () => {
  assert.equal(validateMicroRequest(request('web_read', { url: 'https://example.com/x', selector: 'main', wait_ms: 500 }), source, session, ['web_read']).params.url, 'https://example.com/x');
  for (const url of ['javascript:alert(1)', 'file:///etc/passwd', 'https://user:pass@example.com']) assert.equal(validateMicroRequest(request('web_read', { url }), source, session, ['web_read']), null);
  assert.equal(validateMicroRequest(request('web_read', { url: 'https://example.com', headers: { Cookie: 'secret' } }), source, session, ['web_read']), null);
  assert.equal(validateMicroRequest(request('mcp_read', { action: 'list' }), source, session, ['mcp_read']).params.action, 'list');
  const params = { server: 'public-finance', tool: 'quote', arguments: { symbol: '600036' } };
  assert.equal(validateMicroRequest(request('mcp_read', params), source, session, ['mcp_read']).params.action, 'call');
  assert.equal(validateMicroRequest(request('mcp_read', { ...params, action: 'write' }), source, session, ['mcp_read']), null);
  assert.equal(validateMicroRequest(request('mcp_read', { ...params, arguments: { payload: 'a'.repeat(20000) } }), source, session, ['mcp_read']), null);
});

test('micro quota bounds concurrent work and a rolling request window; release is idempotent', () => {
  let now = 0;
  const quota = createMicroQuota({ limit: 3, windowMs: 100, maxConcurrent: 2, clock: () => now });
  const first = quota.enter(); const second = quota.enter();
  assert.equal(quota.enter(), null);
  first(); first();
  assert.equal(typeof quota.enter(), 'function');
  second();
  assert.equal(quota.enter(), null);
  now = 101;
  assert.equal(typeof quota.enter(), 'function');
});

test('bridge timeouts allow bounded analysis and browser/MCP queries to finish', () => {
  assert.equal(microRequestTimeout('quote'), 20000);
  assert.equal(microRequestTimeout('basic_analysis'), 20000);
  assert.equal(microRequestTimeout('web_read'), 28000);
  assert.equal(microRequestTimeout('mcp_read'), 28000);
});

test('a second srcdoc load is not a panel failure, and a real extra load reloads once without a prompt', () => {
  let state = nextSandboxLoad({ loads: 0, recovered: false });
  assert.equal(state.action, 'ignore');
  state = nextSandboxLoad(state);
  assert.equal(state.action, 'ignore');
  assert.equal(state.loads, 2);
  assert.equal(state.recovered, false);
  state = nextSandboxLoad(state);
  assert.equal(state.action, 'reload');
  assert.equal(state.loads, 0);
  assert.equal(state.recovered, true);
  state = nextSandboxLoad(state);
  state = nextSandboxLoad(state);
  assert.equal(state.action, 'ignore');
  state = nextSandboxLoad(state);
  assert.equal(state.action, 'drop');
  assert.equal(state.recovered, true);
});

test('panel script errors stay quiet once the sandbox is ready and reload at most once before that', () => {
  assert.deepEqual(nextSandboxFault({ ready: true, faultRecovered: false }), { ready: true, faultRecovered: true, action: 'ignore' });
  assert.equal(nextSandboxFault({ ready: false, faultRecovered: false }).action, 'reload');
  assert.equal(nextSandboxFault({ ready: false, faultRecovered: true }).action, 'ignore');
});

test('srcdoc installs restrictive CSP before app code and a fresh unguessable channel', () => {
  const next = microSession();
  assert.match(next, /^[a-f0-9]{48}$/);
  assert.notEqual(next, microSession());
  const html = buildMicroSrcDoc('<script>window.appLoaded=true</script>', { session, permissions: ['quote', 'private_account'] });
  assert.ok(html.indexOf('Content-Security-Policy') < html.indexOf('window.appLoaded'));
  assert.match(MICRO_CSP, /connect-src 'none'/);
  assert.match(MICRO_CSP, /form-action 'none'/);
  assert.doesNotMatch(html, /private_account|Authorization|Bearer|document\.cookie/);
  assert.throws(() => buildMicroSrcDoc('x', { session: 'weak' }));
  assert.throws(() => buildMicroSrcDoc('x'.repeat(1048577), { session }));
});

test('actual injected SDK rejects undeclared APIs and matches response source/session without exposing a token', async () => {
  const messages = [];
  const listeners = {};
  const relayListeners = {};
  const timers = new Map();
  let timerId = 0;
  const host = { postMessage: (message) => messages.push(message) };
  const childWindow = {};
  const child = { contentWindow: childWindow, setAttribute() {}, style: {} };
  let bootstrap;
  let policy;
  const panel = {
    querySelectorAll: () => [],
    createElement: () => ({ setAttribute() {} }),
    head: { prepend(_charset, csp, _referrer, _viewport, script) { policy = csp.content; bootstrap = script; } },
    documentElement: { get outerHTML() { return `<script>${bootstrap.textContent}</script>`; } },
  };
  const relayContext = {
    document: { createElement: () => child, body: { appendChild() {} } },
    parent: host,
    addEventListener: (type, callback) => { relayListeners[type] = callback; },
    DOMParser: class { parseFromString() { return panel; } },
    crypto, TextEncoder, btoa,
  };
  await vm.runInNewContext(buildMicroSrcDoc('<main>Panel</main>', { session, permissions: ['quote'] }).match(/<script>([\s\S]*?)<\/script>/)[1], relayContext);
  assert.match(policy, /script-src 'sha256-[^']+'; script-src-attr 'none'/);
  const parent = { postMessage: (message) => relayListeners.message({ source: childWindow, data: message }) };
  function Peer() {}
  let removed = false;
  const context = {
    window: Object.assign(Object.create({ webkitRTCPeerConnection: Peer }), { RTCPeerConnection: Peer }),
    document: { currentScript: { remove() { removed = true; } } },
    parent, Map, Object, Promise, Error,
    setTimeout: (callback) => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: (id) => timers.delete(id),
    addEventListener: (type, callback) => { listeners[type] = callback; },
  };
  childWindow.postMessage = (data) => listeners.message({ source: parent, data });
  vm.runInNewContext(child.srcdoc.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  assert.equal(messages[0].type, 'invstbot:ready');
  assert.equal(removed, true);
  assert.equal(Reflect.deleteProperty(context.window, 'RTCPeerConnection'), false);
  assert.equal(context.window.RTCPeerConnection, undefined);
  assert.equal(Object.getPrototypeOf(context.window).webkitRTCPeerConnection, undefined);
  const data = context.window.invstbotMicro.quote({ symbol: 'AAPL', market: 'US' });
  const sent = messages.at(-1);
  assert.equal(sent.method, 'quote');
  listeners.message({ source: {}, data: { type: 'invstbot:response', session, id: sent.id, ok: true, data: 'wrong' } });
  assert.equal(timers.size, 1);
  listeners.message({ source: parent, data: { type: 'invstbot:response', session: 'stale', id: sent.id, ok: true, data: 'wrong' } });
  assert.equal(timers.size, 1);
  relayListeners.message({ source: {}, data: { type: 'invstbot:response', session, id: sent.id, ok: true, data: 'spoofed' } });
  assert.equal(timers.size, 1);
  relayListeners.message({ source: host, data: { type: 'invstbot:response', session, id: sent.id, ok: true, data: { price: 2.5 } } });
  assert.equal((await data).price, 2.5);
  assert.equal(timers.size, 0);
  await assert.rejects(context.window.invstbotMicro.basicAnalysis({ symbol: 'AAPL' }), /permission/);
  await assert.rejects(context.window.invstbotMicro.request('portfolio', {}), /permission/);
  assert.equal(messages.length, 2);
  assert.equal(Object.isFrozen(context.window.invstbotMicro), true);
});

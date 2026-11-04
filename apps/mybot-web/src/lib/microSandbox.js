// The iframe has an opaque origin. This bridge is its only data capability;
// neither bearer tokens, cookies, private holdings nor coding tools enter it.
export const MICRO_CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src 'none'; connect-src 'none'; frame-src 'none'; object-src 'none'; worker-src 'none'; form-action 'none'; base-uri 'none'";
export const MICRO_METHODS = Object.freeze({ quote: 'quote', basic_analysis: 'basicAnalysis', web_read: 'web_read', mcp_read: 'mcp_read' });
export const MICRO_RESPONSE_LIMIT = 262144;
export const microRequestTimeout = (method) => ['web_read', 'mcp_read'].includes(method) ? 28000 : 20000;

export function microSession(crypto = globalThis.crypto) {
  const bytes = new Uint8Array(24);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function validateMicroRequest(event, source, session, permissions = []) {
  if (!source || event.source !== source) return null;
  const data = event.data;
  if (!data || data.type !== 'invstbot:request' || data.session !== session) return null;
  if (typeof data.id !== 'string' || !/^[a-z0-9_-]{1,64}$/i.test(data.id)) return null;
  if (!Object.hasOwn(MICRO_METHODS, data.method) || !permissions.includes(data.method)) return null;
  const params = data.params;
  if (!params || typeof params !== 'object' || Array.isArray(params)) return null;
  if (data.method === 'web_read') {
    if (Object.keys(params).some((key) => !['url', 'selector', 'wait_ms'].includes(key))) return null;
    let url;
    try { url = new URL(params.url); } catch { return null; }
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.href.length > 2048) return null;
    if (params.selector !== undefined && (typeof params.selector !== 'string' || params.selector.length > 512)) return null;
    if (params.wait_ms !== undefined && (!Number.isInteger(params.wait_ms) || params.wait_ms < 0 || params.wait_ms > 3000)) return null;
    return { id: data.id, method: 'web_read', params: { url: url.href, ...(params.selector ? { selector: params.selector } : {}), ...(params.wait_ms !== undefined ? { wait_ms: params.wait_ms } : {}) } };
  }
  if (data.method === 'mcp_read') {
    if (Object.keys(params).some((key) => !['action', 'server', 'tool', 'arguments'].includes(key))) return null;
    const action = params.action || 'call';
    if (!['list', 'call'].includes(action)) return null;
    if (action === 'call' && (!/^[a-z0-9_.-]{1,120}$/i.test(params.server || '') || !/^[a-z0-9_.:/-]{1,160}$/i.test(params.tool || ''))) return null;
    if (params.arguments !== undefined && (!params.arguments || typeof params.arguments !== 'object' || Array.isArray(params.arguments))) return null;
    try { if (JSON.stringify(params).length > 16384) return null; } catch { return null; }
    return { id: data.id, method: 'mcp_read', params: { ...params, action } };
  }
  if (Object.keys(params).some((key) => !['symbol', 'market'].includes(key))) return null;
  if (typeof params.symbol !== 'string' || !/^[a-z0-9.:-]{1,32}$/i.test(params.symbol)) return null;
  if (params.market !== undefined && !['CN', 'HK', 'US'].includes(params.market)) return null;
  return { id: data.id, method: MICRO_METHODS[data.method], params: { symbol: params.symbol, ...(params.market ? { market: params.market } : {}) } };
}

export function nextSandboxLoad(state) {
  // A srcdoc iframe fires load once for the empty document and again for the
  // real document. That second event is not navigation. Only a further load
  // is treated as the frame leaving the panel: remount once, then drop it
  // quietly. Nothing here asks the user to refresh.
  const loads = (state?.loads || 0) + 1;
  const recovered = state?.recovered === true;
  if (loads <= 2) return { loads, recovered, action: 'ignore' };
  if (!recovered) return { loads: 0, recovered: true, action: 'reload' };
  return { loads, recovered: true, action: 'drop' };
}

export function nextSandboxFault(state) {
  // App code runs after the bridge reports ready. An uncaught error in a panel
  // that is already up should not cover it with a banner. Before ready, reload
  // once in case the document failed to start; never surface the failure.
  const ready = state?.ready === true;
  const faultRecovered = state?.faultRecovered === true;
  if (ready || faultRecovered) return { ready, faultRecovered: true, action: 'ignore' };
  return { ready, faultRecovered: true, action: 'reload' };
}

export function createMicroQuota({ limit = 30, windowMs = 60000, maxConcurrent = 4, clock = () => Date.now() } = {}) {
  let times = [];
  let concurrent = 0;
  return {
    enter() {
      const now = clock();
      times = times.filter((time) => now - time < windowMs);
      if (times.length >= limit || concurrent >= maxConcurrent) return null;
      times.push(now); concurrent += 1;
      let released = false;
      return () => { if (!released) { concurrent -= 1; released = true; } };
    },
  };
}

function sandboxBridge(session, permissions) {
  // WebRTC ICE traffic bypasses connect-src. The opaque sandbox and frame-src
  // isolate other realms. Remove peer-network constructors in this realm before
  // executing any generated script. The generated script guard fails closed.
  for (const name of [
    'RTCPeerConnection', 'webkitRTCPeerConnection', 'mozRTCPeerConnection',
    'RTCIceGatherer', 'RTCIceTransport', 'RTCDtlsTransport', 'RTCSctpTransport',
    'RTCQuicTransport',
  ]) {
    const disabled = { value: undefined, writable: false, configurable: false };
    Object.defineProperty(window, name, disabled);
    for (let prototype = Object.getPrototypeOf(window); prototype; prototype = Object.getPrototypeOf(prototype)) {
      if (Object.hasOwn(prototype, name)) Object.defineProperty(prototype, name, disabled);
    }
  }
  const pending = new Map();
  let nextId = 0;
  const send = (payload) => parent.postMessage({ ...payload, session }, '*');
  const request = (method, params) => new Promise((resolve, reject) => {
    const normalized = method === 'basicAnalysis' ? 'basic_analysis' : method === 'webRead' ? 'web_read' : method === 'mcp' ? 'mcp_read' : method;
    if (!permissions.includes(normalized)) { reject(new Error('This data permission is not available.')); return; }
    if (pending.size >= 4) { reject(new Error('Please wait before requesting more data.')); return; }
    const id = String(++nextId);
    const timeout = ['web_read', 'mcp_read'].includes(normalized) ? 30000 : 22000;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('Data request timed out. Please retry.')); }, timeout);
    pending.set(id, { resolve, reject, timer });
    send({ type: 'invstbot:request', id, method: normalized, params });
  });
  addEventListener('message', (event) => {
    const data = event.data;
    if (event.source !== parent || !data || data.session !== session || data.type !== 'invstbot:response') return;
    const task = pending.get(data.id);
    if (!task) return;
    clearTimeout(task.timer); pending.delete(data.id);
    if (data.ok) task.resolve(data.data);
    else task.reject(new Error(data.error || 'Data unavailable. Please retry.'));
  });
  Object.defineProperty(window, 'invstbotMicro', { value: Object.freeze({
    request, quote: (params) => request('quote', params), basicAnalysis: (params) => request('basic_analysis', params),
    webRead: (params) => request('web_read', params), mcp: (params) => request('mcp_read', params),
  }), writable: false, configurable: false });
  addEventListener('error', () => send({ type: 'invstbot:error' }));
  addEventListener('unhandledrejection', () => send({ type: 'invstbot:error' }));
  addEventListener('keydown', (event) => { if (event.key === 'Escape' && !event.isComposing) send({ type: 'invstbot:escape' }); });
  document.currentScript?.remove();
  send({ type: 'invstbot:ready' });
}

// The outer frame contains only this trusted relay. It prepares the inner
// document without executing any app code. Hashes deny new inline scripts in
// descendants, and approved scripts cannot run in a fresh, unlocked realm.
async function sandboxRelay(html, session, permissions, bridgeSource, policy) {
  const panel = new DOMParser().parseFromString(html, 'text/html');
  const scripts = [...panel.querySelectorAll('script')];
  if (scripts.length > 128) return;
  const guard = "if (Object.getOwnPropertyDescriptor(window, 'invstbotMicro')?.configurable !== false) throw new Error('Research panel script is outside its sandbox.');";
  for (const script of scripts) {
    const original = script.textContent;
    const strict = /^(?:\s|\/\/[^\r\n]*(?:\r?\n|$)|\/\*[\s\S]*?\*\/)*(['"])use strict\1(?=\s*(?:;|[\r\n]|$))/.test(original);
    script.textContent = (strict ? "'use strict';\n" : '') + guard + '\n' + original;
  }
  const bootstrap = panel.createElement('script');
  const bootstrapSalt = crypto.getRandomValues(new Uint8Array(24));
  // An app can see the CSP hashes but cannot reconstruct the removed bootstrap.
  bootstrap.textContent = '/* ' + btoa(String.fromCharCode(...bootstrapSalt)) + ' */\n(' + bridgeSource + ')(' + JSON.stringify(session) + ',' + JSON.stringify(permissions) + ');';
  const sources = [...new Set([bootstrap, ...scripts].map((script) => script.textContent))];
  const encoder = new TextEncoder();
  const hashes = await Promise.all(sources.map(async (source) => {
    const digest = await crypto.subtle.digest('SHA-256', encoder.encode(source));
    return "'sha256-" + btoa(String.fromCharCode(...new Uint8Array(digest))) + "'";
  }));
  const charset = panel.createElement('meta');
  charset.setAttribute('charset', 'utf-8');
  const csp = panel.createElement('meta');
  csp.httpEquiv = 'Content-Security-Policy';
  csp.content = policy.replace("script-src 'unsafe-inline'", 'script-src ' + hashes.join(' ') + "; script-src-attr 'none'");
  const referrer = panel.createElement('meta');
  referrer.name = 'referrer';
  referrer.content = 'no-referrer';
  const viewport = panel.createElement('meta');
  viewport.name = 'viewport';
  viewport.content = 'width=device-width, initial-scale=1';
  panel.head.prepend(charset, csp, referrer, viewport, bootstrap);
  const child = document.createElement('iframe');
  child.setAttribute('sandbox', 'allow-scripts');
  child.setAttribute('referrerpolicy', 'no-referrer');
  child.setAttribute('title', 'Research panel');
  child.style.cssText = 'display:block;width:100%;height:100%;border:0;background:white';
  addEventListener('message', (event) => {
    const message = event.data;
    if (!message || message.session !== session) return;
    if (event.source === child.contentWindow && ['invstbot:request', 'invstbot:ready', 'invstbot:error', 'invstbot:escape'].includes(message.type)) parent.postMessage(message, '*');
    else if (event.source === parent && message.type === 'invstbot:response') child.contentWindow?.postMessage(message, '*');
  });
  child.srcdoc = '<!doctype html>' + panel.documentElement.outerHTML;
  document.body.appendChild(child);
}

export function buildMicroSrcDoc(html, { session, permissions = [] }) {
  if (typeof html !== 'string' || !html.trim() || html.length > 1048576) throw new Error('Invalid app document.');
  if (!/^[a-f0-9]{48}$/.test(session)) throw new Error('Invalid sandbox session.');
  const allowed = permissions.filter((permission) => Object.hasOwn(MICRO_METHODS, permission));
  const serialized = JSON.stringify([html, session, allowed, sandboxBridge.toString(), MICRO_CSP]).replace(/</g, '\\u003c');
  const relay = `(${sandboxRelay.toString()})(...${serialized});`;
  const relayPolicy = MICRO_CSP.replace("frame-src 'none'", 'frame-src about:');
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${relayPolicy}"><meta name="referrer" content="no-referrer"><style>html,body{margin:0;width:100%;height:100%;overflow:hidden;background:white}</style></head><body><script>${relay}</script></body></html>`;
}

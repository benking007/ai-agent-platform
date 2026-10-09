const path = require('node:path');

const ORIGIN = 'app://myfund';
const API_ORIGIN = 'https://myfund.work';
const SESSION_MARKER = 'desktop-session';
const AUTH_PATHS = new Set([
  '/api/auth/login', '/api/auth/login/code/verify', '/api/auth/register/verify',
  '/api/auth/oauth/google/bind', '/api/auth/oauth/google/exchange',
]);
const CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self'; frame-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'";

function localUrl(raw) {
  try {
    const url = new URL(raw);
    return url.protocol === 'app:' && url.hostname === 'myfund' && !url.port && !url.username && !url.password;
  } catch { return false; }
}

function apiTarget(raw) {
  if (!localUrl(raw)) throw new Error('Untrusted origin');
  const local = new URL(raw);
  const decoded = decodeURIComponent(local.pathname);
  if (!decoded.startsWith('/api/') || /[\\%?#\x00-\x1f]/.test(decoded)) {
    throw new Error('Invalid API path');
  }
  // Canonicalize before endpoint permission checks and token redaction. An
  // encoded slash/letter must not disguise an auth endpoint from the proxy.
  const target = new URL(decoded + local.search, API_ORIGIN);
  if (target.origin !== API_ORIGIN || !target.pathname.startsWith('/api/')) throw new Error('Invalid API target');
  return target;
}

function assetPath(raw, root) {
  if (!localUrl(raw)) throw new Error('Untrusted origin');
  const pathname = decodeURIComponent(new URL(raw).pathname);
  if (pathname.includes('\\') || pathname.includes('\0')) throw new Error('Invalid asset path');
  const resolved = path.resolve(root, '.' + pathname);
  if (resolved !== root && !resolved.startsWith(root + path.sep)) throw new Error('Asset path escapes root');
  return resolved;
}

function trustedSender(event, window) {
  return Boolean(window && event.sender === window.webContents && event.senderFrame
    && event.senderFrame === window.webContents.mainFrame && localUrl(event.senderFrame.url));
}

function externalUrl(raw) {
  try {
    const url = new URL(raw);
    return url.protocol === 'https:' && !url.username && !url.password
      && ['myfund.work', 'accounts.google.com'].includes(url.hostname) && !url.port;
  } catch { return false; }
}

function redactAuth(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return { payload, token: null };
  const clone = { ...payload };
  let token = null;
  for (const key of ['token', 'access_token', 'jwt']) {
    if (typeof clone[key] === 'string' && clone[key]) { token ||= clone[key]; clone[key] = SESSION_MARKER; }
  }
  // Never hand a refresh credential to browser storage.
  delete clone.refresh_token;
  return { payload: clone, token };
}

module.exports = { ORIGIN, API_ORIGIN, SESSION_MARKER, AUTH_PATHS, CSP, localUrl, apiTarget, assetPath, trustedSender, externalUrl, redactAuth };

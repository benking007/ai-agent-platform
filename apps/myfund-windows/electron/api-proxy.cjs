const { apiTarget, AUTH_PATHS, redactAuth } = require('./security.cjs');

function createApiProxy(vault, fetchImpl = fetch, { beforeAuthSave } = {}) {
  return async function proxy(request) {
    const target = apiTarget(request.url);
    // These endpoints can return a JWT; only the main-process login controller
    // may call them. They are never exposed through the renderer API proxy.
    if (target.pathname.startsWith('/api/auth/oauth/google/desktop/')) return new Response(null, { status: 403 });
    const method = request.method.toUpperCase();
    if (!['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) return new Response(null, { status: 405 });
    const headers = new Headers();
    for (const name of ['content-type', 'accept', 'last-event-id']) {
      if (request.headers.has(name)) headers.set(name, request.headers.get(name));
    }
    const isPublic = target.pathname.startsWith('/api/auth/') || target.pathname.startsWith('/api/shares/');
    if (!isPublic && vault.token) headers.set('Authorization', `Bearer ${vault.token}`);
    const body = ['GET', 'HEAD'].includes(method) ? undefined : await request.arrayBuffer();
    if (body && body.byteLength > 32 * 1024 * 1024) return new Response('文件过大', { status: 413 });
    const controller = new AbortController();
    const abort = () => controller.abort();
    request.signal.addEventListener('abort', abort, { once: true });
    if (request.signal.aborted) controller.abort();
    const timer = setTimeout(abort, 30_000);
    let upstream;
    try {
      // A redirect must never receive the account credential on a different host.
      upstream = await fetchImpl(target, { method, headers, body, redirect: 'error', signal: controller.signal });
    } catch {
      request.signal.removeEventListener('abort', abort);
      return new Response(JSON.stringify({ detail: '网络连接失败或超时，请重试' }), { status: 502, headers: { 'content-type': 'application/json' } });
    } finally { clearTimeout(timer); }
    const responseHeaders = new Headers({ 'cache-control': 'no-store' });
    for (const name of ['content-type', 'content-disposition', 'retry-after']) {
      if (upstream.headers.has(name)) responseHeaders.set(name, upstream.headers.get(name));
    }
    if (upstream.status === 401 && !isPublic) await vault.clear();
    if (upstream.ok && AUTH_PATHS.has(target.pathname) && upstream.headers.get('content-type')?.includes('json')) {
      request.signal.removeEventListener('abort', abort);
      const { payload, token } = redactAuth(await upstream.json());
      if (token) { await beforeAuthSave?.(); await vault.save(token); }
      return new Response(JSON.stringify(payload), { status: upstream.status, headers: responseHeaders });
    }
    // Preserve streaming; do not buffer event streams or impose a 30s stream lifetime.
    const reader = upstream.body?.getReader();
    const cleanup = () => request.signal.removeEventListener('abort', abort);
    const stream = reader ? new ReadableStream({
      async pull(sink) {
        try { const { done, value } = await reader.read(); if (done) { cleanup(); sink.close(); } else sink.enqueue(value); }
        catch (error) { cleanup(); sink.error(error); }
      },
      cancel(reason) { cleanup(); controller.abort(); return reader.cancel(reason); },
    }) : null;
    if (!reader) cleanup();
    return new Response(stream, { status: upstream.status, headers: responseHeaders });
  };
}
module.exports = { createApiProxy };

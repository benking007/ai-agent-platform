import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test } from 'node:test';

// Native storage/config modules are not needed to exercise the actual mobile
// HTTP adapter. Keep its request/polling/error code unchanged and stub only
// native environment boundaries when Node imports api.ts.
registerHooks({
  resolve(specifier, context, nextResolve) {
    const source = specifier === 'expo/fetch' ? 'export const fetch = (...args) => globalThis.fetch(...args);'
      : context.parentURL?.endsWith('/lib/api.ts') && specifier === './config' ? 'export const API_BASE_URL = "https://mobile.test";'
      : context.parentURL?.endsWith('/lib/api.ts') && specifier === './session' ? 'export const getToken = async () => "synthetic-token";'
      : null;
    return source ? { url: `data:text/javascript,${encodeURIComponent(source)}`, shortCircuit: true } : nextResolve(specifier, context);
  },
});

const { request, ApiError, onUnauthorized } = await import('../src/lib/api.ts');
const id = '12345678-1234-1234-1234-123456789012';
const pollPath = `/api/v1/service-commands/${id}`;

test('mobile unwraps a durable command through authenticated same-origin polling', async (context) => {
  const calls: { url: string; options: RequestInit }[] = [];
  context.mock.method(globalThis, 'fetch', async (url: string, options: RequestInit) => {
    calls.push({ url, options });
    return calls.length === 1
      ? new Response(JSON.stringify({ service_command: { id, poll_path: pollPath, status: 'queued' } }), { status: 202 })
      : new Response(JSON.stringify({ service_command: { id, result: { status: 201, body: { answer: 'done' } } } }), { status: 200 });
  });
  assert.deepEqual(await request('/api/v1/bots/1/research', { method: 'POST', body: { question: 'q' } }), { answer: 'done' });
  assert.deepEqual(calls.map((call) => call.url), ['https://mobile.test/api/v1/bots/1/research', `https://mobile.test${pollPath}`]);
  assert.ok((calls[0].options.headers as Record<string, string>)['Idempotency-Key']);
  assert.equal((calls[1].options.headers as Record<string, string>).Authorization, 'Bearer synthetic-token');
});

test('mobile command failure retains the real status and triggers sign-out on 401', async (context) => {
  let calls = 0;
  context.mock.method(globalThis, 'fetch', async () => ++calls === 1
    ? new Response(JSON.stringify({ service_command: { id, poll_path: pollPath } }), { status: 202 })
    : new Response(JSON.stringify({ service_command: { id, result: { status: 401, body: { detail: '登录已失效' } } } }), { status: 200 }));
  let unauthorized = 0; const unsubscribe = onUnauthorized(() => unauthorized++);
  try {
    await assert.rejects(request('/api/v1/bots/1/research', { method: 'POST' }), (error: unknown) => error instanceof ApiError && error.status === 401);
    assert.equal(unauthorized, 1);
  } finally { unsubscribe(); }
});

test('mobile refuses a server-supplied foreign polling URL', async (context) => {
  let calls = 0;
  context.mock.method(globalThis, 'fetch', async () => {
    calls++;
    return new Response(JSON.stringify({ service_command: { id, poll_path: 'https://foreign.test/steal' } }), { status: 202 });
  });
  await assert.rejects(request('/api/v1/bots/1/research', { method: 'POST' }), ApiError);
  assert.equal(calls, 1);
});

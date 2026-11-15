import assert from 'node:assert/strict';
import test from 'node:test';

import { authApi, automationsApi, mybotsApi, request, setToken, streamRun, streamUserEvents } from './api.js';
import { NETWORK_UNSTABLE } from './lib/liveStream.js';
import { clearRunTails, readRunTail, writeRunTail } from './lib/runHistory.js';

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function withFetch(handler) {
  const original = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options });
    return handler(url, options);
  };
  return {
    calls,
    restore() {
      globalThis.fetch = original;
    },
  };
}

test('durable 202 work follows only its product cursor and returns the original response contract', async () => {
  const id = '96636dad-3b39-40c7-9cff-e2b5f9f68ea8';
  const poll = `/api/v1/service-commands/${id}`;
  const mock = withFetch((url) => url === poll
    ? jsonResponse({ service_command: { id, status: 'done', result: { status: 201, body: { draft: 'ready' } } } })
    : jsonResponse({ service_command: { id, status: 'queued', poll_path: poll } }, 202));
  try {
    assert.deepEqual(await request('/api/automations/generate', { method: 'POST', body: { goal: 'q' } }), { draft: 'ready' });
    assert.equal(mock.calls.length, 2);
    assert.match(mock.calls[0].options.headers['Idempotency-Key'], /^[A-Za-z0-9][A-Za-z0-9_.:-]+$/);
    assert.equal(mock.calls[1].options.method, 'GET');
    assert.equal(mock.calls[1].options.headers.Authorization, mock.calls[0].options.headers.Authorization);
  } finally { mock.restore(); }
});

test('durable result failure keeps its HTTP status and does not become a successful draft', async () => {
  const id = '96636dad-3b39-40c7-9cff-e2b5f9f68ea8';
  const poll = `/api/v1/service-commands/${id}`;
  const mock = withFetch((url) => url === poll
    ? jsonResponse({ service_command: { id, status: 'uncertain', result: { status: 409, body: { detail: '请查看原记录' } } } })
    : jsonResponse({ service_command: { id, status: 'queued', poll_path: poll } }, 202));
  try {
    await assert.rejects(request('/api/automations/generate', { method: 'POST', body: {} }), (error) => error.status === 409 && error.message === '请查看原记录');
  } finally { mock.restore(); }
});

test('durable response cannot turn polling into an arbitrary URL request', async () => {
  const id = '96636dad-3b39-40c7-9cff-e2b5f9f68ea8';
  const mock = withFetch(() => jsonResponse({ service_command: { id, status: 'queued', poll_path: 'https://elsewhere.invalid/private' } }, 202));
  try {
    await assert.rejects(request('/api/automations/generate', { method: 'POST', body: {} }));
    assert.equal(mock.calls.length, 1);
  } finally { mock.restore(); }
});

test('work turn plans and controls remain bot/run scoped and preserve optimistic versions', async () => {
  const mock = withFetch(() => jsonResponse({ plan: { run_id: 7, plan_version: 2 }, run: { id: 7 } }));
  try {
    await mybotsApi.runPlan('bot/2', 'run/7');
    assert.equal(mock.calls[0].url, '/api/mybots/bot%2F2/runs/run%2F7/plan');
    const body = { action: 'steer', expected_plan_version: 2, goal_revision: 1, text: '只研究现金流', client_request_id: 'control-1' };
    await mybotsApi.controlRun(2, 7, body);
    await mybotsApi.controlRun(2, 7, body);
    assert.equal(mock.calls[1].url, '/api/mybots/2/runs/7/control');
    assert.equal(mock.calls[1].options.method, 'POST');
    assert.equal(mock.calls[1].options.body, mock.calls[2].options.body);
    assert.deepEqual(JSON.parse(mock.calls[1].options.body), body);
  } finally { mock.restore(); }
});

test('a control conflict exposes the latest plan without pretending the action succeeded', async () => {
  const latest = { run_id: 7, plan_version: 3 };
  const mock = withFetch(() => jsonResponse({ detail: { code: 'plan_version_conflict', message: '计划已更新', plan: latest } }, 409));
  try {
    await assert.rejects(mybotsApi.controlRun(2, 7, { action: 'pause', expected_plan_version: 2 }), (err) => err.status === 409 && err.message === '计划已更新' && err.detail.plan.plan_version === 3);
  } finally { mock.restore(); }
});

test('legacy cancellation targets one exact bot/run and does not abort the caller before acknowledgement', async () => {
  const controller = new AbortController();
  const mock = withFetch(() => jsonResponse({ run: { id: 7, bot_id: 2, status: 'cancelled' } }));
  try {
    const result = await mybotsApi.cancelRun('bot/2', 'run/7', { signal: controller.signal });
    assert.equal(mock.calls[0].url, '/api/mybots/bot%2F2/runs/run%2F7/cancel');
    assert.equal(mock.calls[0].options.method, 'POST');
    assert.equal(mock.calls[0].options.signal, controller.signal);
    assert.equal(controller.signal.aborted, false);
    assert.equal(result.run.status, 'cancelled');
  } finally { mock.restore(); }
});

test('bot deletion uses the bot-scoped DELETE route and propagates a busy response', async () => {
  const mock = withFetch((url) => url.endsWith('/busy')
    ? jsonResponse({ detail: 'still running' }, 409)
    : new Response(null, { status: 204 }));
  try {
    assert.equal(await mybotsApi.delete('bot/7'), null);
    assert.equal(mock.calls[0].url, '/api/mybots/bot%2F7');
    assert.equal(mock.calls[0].options.method, 'DELETE');
    await assert.rejects(mybotsApi.delete('busy'), (err) => err.status === 409);
  } finally {
    mock.restore();
  }
});

test('login posts email, password and captcha fields', async () => {
  const mock = withFetch(() => jsonResponse({ token: 'tok' }));
  try {
    const data = await authApi.login({
      email: 'ben@example.com',
      password: 'secret',
      captcha_id: 'cid-1',
      captcha_text: 'AB12',
    });
    assert.equal(data.token, 'tok');
    assert.equal(mock.calls.length, 1);
    assert.equal(mock.calls[0].url, '/api/auth/login');
    assert.equal(mock.calls[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(mock.calls[0].options.body), {
      email: 'ben@example.com',
      password: 'secret',
      captcha_id: 'cid-1',
      captcha_text: 'AB12',
    });
  } finally {
    mock.restore();
  }
});

test('registration binds email verification to the pending registration and preserves leading zeros', async () => {
  const tokenStore = new Map();
  const previousStorage = globalThis.localStorage;
  globalThis.localStorage = {
    getItem: (key) => tokenStore.get(key) || null,
    setItem: (key, value) => tokenStore.set(key, value),
    removeItem: (key) => tokenStore.delete(key),
  };
  const mock = withFetch((url) => url === '/api/auth/register'
    ? jsonResponse({ sent: true, email: 'new@example.com', register_token: 'pending-session' })
    : jsonResponse({ token: 'verified-login-token' }));
  try {
    const fields = {
      email: 'new@example.com', password: 'Example1234', password_confirm: 'Example1234',
      captcha_id: 'graphic-once', captcha_text: 'AB12', timezone: 'Asia/Shanghai',
    };
    const pending = await authApi.register(fields);
    assert.equal(pending.sent, true);
    assert.equal(tokenStore.size, 0, 'sending email must not establish a logged-in session');
    assert.equal(mock.calls[0].url, '/api/auth/register');
    assert.equal(mock.calls[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(mock.calls[0].options.body), fields);
    const verified = await authApi.registerVerify({ email: fields.email, code: '00123456', register_token: pending.register_token });
    assert.equal(verified.token, 'verified-login-token');
    assert.equal(mock.calls[1].url, '/api/auth/register/verify');
    assert.equal(mock.calls[1].options.method, 'POST');
    assert.deepEqual(JSON.parse(mock.calls[1].options.body), {
      email: fields.email, code: '00123456', register_token: 'pending-session',
    });
    assert.equal(tokenStore.size, 0, 'only the successful UI login handler should persist a session');
  } finally {
    mock.restore();
    if (previousStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = previousStorage;
  }
});

test('registration surfaces an existing email and rejects a failed verification without logging in', async () => {
  const mock = withFetch((url) => url === '/api/auth/register'
    ? jsonResponse({ detail: '该邮箱已被注册' }, 409)
    : jsonResponse({ detail: '邮箱验证码错误或已过期' }, 400));
  try {
    await assert.rejects(authApi.register({ email: 'taken@example.com' }), (err) => err.status === 409 && err.message === '该邮箱已被注册');
    await assert.rejects(authApi.registerVerify({ email: 'new@example.com', code: '00000000', register_token: 'pending-session' }), (err) => err.status === 400 && err.message === '邮箱验证码错误或已过期');
  } finally { mock.restore(); }
});

test('message retries send the stable client request ID without changing legacy sends', async () => {
  const mock = withFetch(() => jsonResponse({ run_id: 4, status: 'running' }, 202));
  try {
    const attachments = [{ id: 'file-00000001', kind: 'file', name: 'a.csv' }];
    await mybotsApi.send(2, 'hello', attachments, { clientRequestId: 'request-1' });
    await mybotsApi.send(2, 'hello', attachments, { clientRequestId: 'request-1' });
    assert.deepEqual(JSON.parse(mock.calls[0].options.body), {
      text: 'hello', attachments, client_request_id: 'request-1',
    });
    assert.equal(mock.calls[0].options.body, mock.calls[1].options.body);
    await mybotsApi.send(2, 'legacy');
    assert.deepEqual(JSON.parse(mock.calls[2].options.body), { text: 'legacy' });
  } finally {
    mock.restore();
  }
});

test('captcha, loginCode and loginCodeVerify hit the auth endpoints', async () => {
  const mock = withFetch((url) => {
    if (url === '/api/auth/captcha') {
      return jsonResponse({ captcha_id: 'c', captcha_image: 'abc' });
    }
    if (url === '/api/auth/login/code') return jsonResponse({ sent: true });
    if (url === '/api/auth/login/code/verify') return jsonResponse({ token: 'jwt' });
    return jsonResponse({ detail: 'unexpected' }, 500);
  });
  try {
    const captcha = await authApi.captcha();
    assert.equal(captcha.captcha_id, 'c');
    assert.equal(mock.calls[0].url, '/api/auth/captcha');

    const sent = await authApi.loginCode({
      email: 'ben@example.com',
      captcha_id: 'cid-2',
      captcha_text: 'XY9',
    });
    assert.deepEqual(sent, { sent: true });
    assert.equal(mock.calls[1].url, '/api/auth/login/code');
    assert.deepEqual(JSON.parse(mock.calls[1].options.body), {
      email: 'ben@example.com',
      captcha_id: 'cid-2',
      captcha_text: 'XY9',
    });

    const verified = await authApi.loginCodeVerify({
      email: 'ben@example.com',
      code: '12345678',
    });
    assert.equal(verified.token, 'jwt');
    assert.equal(mock.calls[2].url, '/api/auth/login/code/verify');
    assert.deepEqual(JSON.parse(mock.calls[2].options.body), {
      email: 'ben@example.com',
      code: '12345678',
    });
  } finally {
    mock.restore();
  }
});

test('proposal confirm hits automations create then approve', async () => {
  const mock = withFetch((url, options = {}) => {
    const method = String(options.method || 'GET').toUpperCase();
    if (url === '/api/automations' && method === 'POST') {
      return jsonResponse({ id: 44, status: 'pending_approval' }, 201);
    }
    if (url === '/api/automations' && method === 'GET') {
      return jsonResponse([
        {
          id: 44,
          status: 'failed',
          rejected_reason: '任务契约质量检查失败：required_dimensions: 必答问题须与目标相关且可验证',
        },
      ]);
    }
    if (url === '/api/automations/44/approve') return jsonResponse({ id: 44, status: 'building' });
    if (url === '/api/automations/44/reject') return jsonResponse({ id: 44, status: 'rejected' });
    return jsonResponse({ detail: 'unexpected' }, 500);
  });
  try {
    const created = await automationsApi.create({ name: '茅台提醒', status: 'pending_approval' });
    assert.equal(created.id, 44);
    assert.equal(mock.calls[0].url, '/api/automations');
    assert.equal(mock.calls[0].options.method, 'POST');

    const approved = await automationsApi.approve(44);
    assert.equal(approved.status, 'building');
    assert.equal(mock.calls[1].url, '/api/automations/44/approve');

    const listed = await automationsApi.list();
    assert.equal(listed[0].status, 'failed');
    assert.match(listed[0].rejected_reason, /任务契约质量检查失败/);
    assert.equal(mock.calls[2].url, '/api/automations');

    const rejected = await automationsApi.reject(44);
    assert.equal(rejected.status, 'rejected');
    assert.equal(mock.calls[3].url, '/api/automations/44/reject');
  } finally {
    mock.restore();
  }
});

test('task approval confirm and cancel hit the bot approval routes', async () => {
  const mock = withFetch((url) => {
    if (String(url).endsWith('/confirm')) return jsonResponse({ id: 12, status: 'active' }, 201);
    return jsonResponse({
      type: 'task_approval',
      approval_id: 6,
      status: 'rejected',
      actions: [],
    });
  });
  try {
    const confirmed = await mybotsApi.confirmTaskApproval(7, 6);
    assert.equal(confirmed.id, 12);
    assert.equal(mock.calls[0].url, '/api/mybots/7/task-approvals/6/confirm');
    assert.equal(mock.calls[0].options.method, 'POST');
    const cancelled = await mybotsApi.cancelTaskApproval(7, 6);
    assert.equal(cancelled.status, 'rejected');
    assert.equal(mock.calls[1].url, '/api/mybots/7/task-approvals/6/cancel');
    assert.equal(mock.calls[1].options.method, 'POST');
  } finally {
    mock.restore();
  }
});

test('peerThread reads the in-app delivery conversation', async () => {
  const mock = withFetch(() => jsonResponse({
    call_id: 'exp_1',
    readonly: true,
    continuable: false,
    messages: [],
  }));
  try {
    const data = await mybotsApi.peerThread(7, 'exp_1');
    assert.equal(data.call_id, 'exp_1');
    assert.equal(data.continuable, false);
    assert.equal(mock.calls.length, 1);
    assert.equal(mock.calls[0].url, '/api/mybots/7/deliveries/exp_1/thread');
    assert.equal(String(mock.calls[0].options.method || 'GET').toUpperCase(), 'GET');
  } finally {
    mock.restore();
  }
});

test('aborted stream swallows Safari Load failed', async () => {
  const controller = new AbortController();
  controller.abort();
  const mock = withFetch(() => {
    throw new TypeError('Load failed');
  });
  try {
    await streamRun(4, 9, { signal: controller.signal, onEvent() {} });
    assert.equal(mock.calls.length, 1);
    assert.match(String(mock.calls[0].url), /\/api\/mybots\/4\/runs\/9\/stream/);
    assert.equal(mock.calls[0].options.signal.aborted, true);
  } finally {
    mock.restore();
  }
});

test('a live local stream still forwards meta and answer deltas', async () => {
  const events = [];
  const payload = [
    'event: meta',
    'data: {"seq":1,"kind":"meta","execution":"local"}',
    '',
    'event: answer_delta',
    'data: {"seq":2,"kind":"answer_delta","text":"现价"}',
    '',
    '',
  ].join('\n');
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(payload));
      controller.close();
    },
  });
  const mock = withFetch(() => new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  }));
  try {
    await streamRun(4, 8, { onEvent: (event) => events.push(event) });
    assert.equal(events.length, 2);
    assert.equal(events[0].execution, 'local');
    assert.equal(events[1].kind, 'answer_delta');
    assert.equal(events[1].text, '现价');
  } finally {
    mock.restore();
  }
});

test('a stalled stream times out as a recoverable network failure', { timeout: 2000 }, async () => {
  const controller = new AbortController();
  let release;
  const hung = new Promise((resolve) => {
    release = resolve;
  });
  const body = new ReadableStream({
    async pull(ctrl) {
      await hung;
      ctrl.close();
    },
  });
  const mock = withFetch(() => new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  }));
  try {
    await assert.rejects(
      () => streamRun(4, 8, { signal: controller.signal, idleMs: 40, onEvent() {} }),
      (err) => err?.recoverableNetwork === true && err.message === NETWORK_UNSTABLE,
    );
    assert.equal(controller.signal.aborted, false);
  } finally {
    release();
    mock.restore();
  }
});

test('sse comment pings reset the idle timeout', { timeout: 2000 }, async () => {
  const controller = new AbortController();
  let push;
  const body = new ReadableStream({
    start(ctrl) {
      push = ctrl;
    },
  });
  const mock = withFetch(() => new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  }));
  const encoder = new TextEncoder();
  try {
    const pending = streamRun(4, 8, {
      signal: controller.signal,
      idleMs: 180,
      onEvent() {},
    });
    await new Promise((resolve) => setTimeout(resolve, 100));
    push.enqueue(encoder.encode(': ping\n\n'));
    await new Promise((resolve) => setTimeout(resolve, 100));
    push.enqueue(encoder.encode(
      'event: done\ndata: {"seq":1,"kind":"done","status":"succeeded","answer":"好"}\n\n',
    ));
    push.close();
    await pending;
    assert.equal(controller.signal.aborted, false);
  } finally {
    mock.restore();
  }
});

test('an open stream still rejects a real Load failed', async () => {
  const mock = withFetch(() => {
    throw new TypeError('Load failed');
  });
  try {
    await assert.rejects(
      () => streamRun(4, 8, { onEvent() {} }),
      (err) => err instanceof TypeError && err.message === 'Load failed',
    );
  } finally {
    mock.restore();
  }
});

test('user event stream keeps bearer, after, and the same SSE records', async () => {
  const previous = globalThis.localStorage;
  const saved = new Map();
  globalThis.localStorage = {
    getItem: (key) => (saved.has(key) ? saved.get(key) : null),
    setItem: (key, value) => saved.set(key, String(value)),
    removeItem: (key) => saved.delete(key),
  };
  setToken('tok-events');
  const events = [];
  let opened = null;
  const payload = [
    'id: 4',
    'event: run_started',
    'data: {"seq":4,"kind":"run_started","bot_id":2,"run_id":9,"source":"schedule","created_at":"t","status":"running"}',
    '',
    'id: 5',
    'event: ping',
    'data: {"seq":5,"kind":"ping","bot_id":0}',
    '',
    '',
  ].join('\n');
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(payload));
      controller.close();
    },
  });
  const mock = withFetch(() => new Response(body, {
    status: 200,
    headers: {
      'Content-Type': 'text/event-stream',
      'X-Mybot-Events-Gap': '1',
      'X-Mybot-Events-Cursor': '5',
    },
  }));
  try {
    await streamUserEvents({
      after: 3,
      onOpen: (info) => {
        opened = info;
      },
      onEvent: (event) => events.push(event),
    });
    assert.equal(mock.calls.length, 1);
    assert.equal(mock.calls[0].url, '/api/mybots/events?after=3');
    assert.equal(mock.calls[0].options.headers.Authorization, 'Bearer tok-events');
    assert.equal(mock.calls[0].options.headers['Last-Event-ID'], '3');
    assert.equal(opened.gap, true);
    assert.equal(opened.cursor, 5);
    assert.equal(events.length, 2);
    assert.equal(events[0].kind, 'run_started');
    assert.equal(events[0].bot_id, 2);
    assert.equal(events[0].run_id, 9);
    assert.equal(events[0].source, 'schedule');
    assert.equal(events[0].seq, 4);
    assert.equal(events[1].kind, 'ping');
    assert.equal('answer' in events[0], false);
  } finally {
    mock.restore();
    setToken('');
    if (previous) globalThis.localStorage = previous;
    else delete globalThis.localStorage;
  }
});

test('runs requests the latest page or an older page before an id', async () => {
  const mock = withFetch(() => jsonResponse({ runs: [{ id: 8 }, { id: 9 }], has_more: true }));
  try {
    const latest = await mybotsApi.runs(7);
    assert.deepEqual(latest.runs.map((run) => run.id), [8, 9]);
    assert.equal(latest.has_more, true);
    assert.equal(mock.calls[0].url, '/api/mybots/7/runs');

    const page = await mybotsApi.runs(7, { limit: 30, beforeId: 8 });
    assert.equal(mock.calls[1].url, '/api/mybots/7/runs?limit=30&before_id=8');
    assert.equal(String(mock.calls[1].options.method || 'GET').toUpperCase(), 'GET');
  } finally {
    mock.restore();
  }
});

test('changing the auth token drops the in-memory run tail', () => {
  const key = 'mybot_token';
  const store = new Map();
  const previous = globalThis.localStorage;
  globalThis.localStorage = {
    getItem(name) { return store.has(name) ? store.get(name) : null; },
    setItem(name, value) { store.set(name, String(value)); },
    removeItem(name) { store.delete(name); },
  };
  clearRunTails();
  try {
    writeRunTail(3, { runs: [{ id: 1, answer: 'a' }], hasMore: true, fetchedAt: 1 });
    setToken('user-a');
    assert.equal(readRunTail(3), null);
    assert.equal(localStorage.getItem(key), 'user-a');

    writeRunTail(3, { runs: [{ id: 2 }], hasMore: false, fetchedAt: 2 });
    setToken('user-a');
    assert.equal(readRunTail(3).runs[0].id, 2);

    setToken('');
    assert.equal(readRunTail(3), null);
    assert.equal(localStorage.getItem(key), null);
  } finally {
    if (previous) globalThis.localStorage = previous;
    else delete globalThis.localStorage;
    clearRunTails();
  }
});

test('bot schedules list and enabled patch', async () => {
  const mock = withFetch((url, options = {}) => {
    const method = String(options.method || 'GET').toUpperCase();
    if (method === 'PATCH') {
      return jsonResponse({ id: 9, enabled: false, status: 'paused' });
    }
    return jsonResponse({
      items: [{ id: 9, name: '早报', enabled: true }],
      notify_channels: [],
      enabled_count: 1,
    });
  });
  try {
    const listed = await mybotsApi.schedules(7);
    assert.equal(listed.enabled_count, 1);
    assert.equal(mock.calls[0].url, '/api/mybots/7/schedules');
    assert.equal(mock.calls[0].options.method, 'GET');

    const saved = await mybotsApi.updateSchedule(7, 9, { enabled: false });
    assert.equal(saved.enabled, false);
    assert.equal(mock.calls[1].url, '/api/mybots/7/schedules/9');
    assert.equal(mock.calls[1].options.method, 'PATCH');
    assert.deepEqual(JSON.parse(mock.calls[1].options.body), { enabled: false });
  } finally {
    mock.restore();
  }
});

test('routine webhook endpoints are bot-scoped', async () => {
  const mock = withFetch((url, options = {}) => {
    const method = String(options.method || 'GET').toUpperCase();
    if (method === 'DELETE') return new Response(null, { status: 204 });
    return jsonResponse({ webhook: { hook_id: 'rh_x', enabled: method !== 'PATCH', secret: method === 'POST' ? 'whsec_x' : undefined } });
  });
  try {
    await mybotsApi.routineWebhook(7, 9);
    const issued = await mybotsApi.issueRoutineWebhook(7, 9);
    assert.equal(issued.webhook.secret, 'whsec_x');
    await mybotsApi.updateRoutineWebhook(7, 9, { enabled: false });
    await mybotsApi.deleteRoutineWebhook(7, 9);
    assert.deepEqual(
      mock.calls.map((call) => [String(call.options.method || 'GET').toUpperCase(), call.url]),
      [
        ['GET', '/api/mybots/7/routines/9/webhook'],
        ['POST', '/api/mybots/7/routines/9/webhook'],
        ['PATCH', '/api/mybots/7/routines/9/webhook'],
        ['DELETE', '/api/mybots/7/routines/9/webhook'],
      ],
    );
    assert.deepEqual(JSON.parse(mock.calls[2].options.body), { enabled: false });
  } finally {
    mock.restore();
  }
});

test('bot memos list preview and delete stay on this bot', async () => {
  const mock = withFetch((url, options = {}) => {
    const method = String(options.method || 'GET').toUpperCase();
    if (method === 'DELETE') {
      return jsonResponse({ ok: true, deleted: true, id: 3 });
    }
    if (String(url).endsWith('/memos/preview')) {
      return jsonResponse({ char_count: 12, selected_ids: [3], dropped_ids: [] });
    }
    return jsonResponse({
      items: [{ id: 3, what: '不喝咖啡', injection: 'selected' }],
      preview: { char_count: 12, char_cap: 2000, inject_limit: 50, selected_ids: [3] },
    });
  });
  try {
    const listed = await mybotsApi.memos(7, { includeExpired: true });
    assert.equal(listed.items[0].what, '不喝咖啡');
    assert.equal(mock.calls[0].url, '/api/mybots/7/memos?include_expired=true');
    const plain = await mybotsApi.memos(7);
    assert.equal(plain.preview.inject_limit, 50);
    assert.equal(mock.calls[1].url, '/api/mybots/7/memos');
    const preview = await mybotsApi.memoPreview(7);
    assert.equal(preview.char_count, 12);
    assert.equal(mock.calls[2].url, '/api/mybots/7/memos/preview');
    const removed = await mybotsApi.deleteMemo(7, 3);
    assert.equal(removed.deleted, true);
    assert.equal(mock.calls[3].url, '/api/mybots/7/memos/3');
    assert.equal(mock.calls[3].options.method, 'DELETE');
  } finally {
    mock.restore();
  }
});

test('library list and upload omit json content type', async () => {
  const mock = withFetch((url, options = {}) => {
    const method = String(options.method || 'GET').toUpperCase();
    if (method === 'POST') {
      return jsonResponse({ id: 4, kind: 'file', title: '笔记.md' });
    }
    if (String(url).endsWith('/file')) {
      return new Response(new Blob(['hi']), { status: 200 });
    }
    if (String(url).includes('/library/4')) {
      return jsonResponse({ id: 4, preview: { type: 'text', text: 'hi' } });
    }
    return jsonResponse({ items: [{ id: 4, title: '笔记.md', kind: 'file' }] });
  });
  try {
    const listed = await mybotsApi.library(7);
    assert.equal(listed.items[0].title, '笔记.md');
    assert.equal(mock.calls[0].url, '/api/mybots/7/library');
    const item = await mybotsApi.libraryItem(7, 4);
    assert.equal(item.preview.type, 'text');
    const blob = await mybotsApi.libraryFile(7, 4);
    assert.equal(typeof blob.text, 'function');
    const file = new File(['# 笔记'], '笔记.md', { type: 'text/markdown' });
    const uploaded = await mybotsApi.upload(7, file);
    assert.equal(uploaded.id, 4);
    assert.equal(mock.calls[3].url, '/api/mybots/7/upload');
    assert.equal(mock.calls[3].options.method, 'POST');
    assert.equal(mock.calls[3].options.headers['Content-Type'], undefined);
    assert.equal(typeof mock.calls[3].options.body?.get, 'function');
  } finally {
    mock.restore();
  }
});

test('send posts attachment ids and file bytes stay off the text line', async () => {
  const fileId = 'a'.repeat(32);
  const mock = withFetch((url) => {
    if (String(url).includes('/uploads/')) return new Response(new Blob(['png']), { status: 200 });
    return jsonResponse({ run_id: 9 });
  });
  try {
    await mybotsApi.send(7, '看看这张图', [{ id: fileId, kind: 'image', name: 'bot.png' }]);
    const body = JSON.parse(mock.calls[0].options.body);
    assert.equal(mock.calls[0].url, '/api/mybots/7/messages');
    assert.equal(body.text, '看看这张图');
    assert.equal(body.attachments[0].id, fileId);
    assert.equal(body.attachments[0].kind, 'image');
    assert.equal(JSON.stringify(body).includes('附件：'), false);
    const blob = await mybotsApi.fileBlob(7, fileId);
    assert.equal(typeof blob.text, 'function');
    assert.equal(mock.calls[1].url, `/api/mybots/7/uploads/${fileId}`);
    assert.equal(String(mock.calls[1].url).includes('Authorization'), false);
    assert.equal(String(mock.calls[1].url).includes('token='), false);
  } finally {
    mock.restore();
  }
});

test('mybots update patches icon config', async () => {
  const mock = withFetch(() => jsonResponse({
    id: 3,
    name: '工程师',
    icon: { shape: 'circle', color: '#F97316' },
  }));
  try {
    const data = await mybotsApi.update(3, { icon: { shape: 'circle', color: '#F97316' } });
    assert.equal(data.icon.shape, 'circle');
    assert.equal(mock.calls[0].url, '/api/mybots/3');
    assert.equal(mock.calls[0].options.method, 'PATCH');
    assert.deepEqual(JSON.parse(mock.calls[0].options.body), {
      icon: { shape: 'circle', color: '#F97316' },
    });
  } finally {
    mock.restore();
  }
});

test('tool approval and approval policy routes', async () => {
  const mock = withFetch(() => jsonResponse({ ok: true }));
  try {
    await mybotsApi.approveToolApproval(7, 5, { remember: true });
    assert.equal(mock.calls[0].url, '/api/mybots/7/tool-approvals/5/approve');
    assert.equal(mock.calls[0].options.method, 'POST');
    assert.match(String(mock.calls[0].options.body), /"remember":true/);
    await mybotsApi.rejectToolApproval(7, 5);
    assert.equal(mock.calls[1].url, '/api/mybots/7/tool-approvals/5/reject');
    await mybotsApi.toolApprovals(7);
    assert.equal(mock.calls[2].url, '/api/mybots/7/tool-approvals?status=pending');
    await mybotsApi.approvalPolicy(7);
    assert.equal(mock.calls[3].url, '/api/mybots/7/approval-policy');
    await mybotsApi.saveApprovalPolicy(7, { mode: 'ask', allow: [], block: [], external_strict: true });
    assert.equal(mock.calls[4].options.method, 'PUT');
  } finally {
    mock.restore();
  }
});

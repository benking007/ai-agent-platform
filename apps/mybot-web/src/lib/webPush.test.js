import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { planBrowserNotification } from './browserNotify.js';
import {
  bufferToUrlBase64,
  isPushOpenPath,
  offlinePushNote,
  pushRunTag,
  readOfflinePushState,
  setOfflinePushEnabled,
  setPushAllFinishes,
  shouldPresentPush,
  urlBase64ToUint8Array,
} from './webPush.js';

function publicKey() {
  const raw = new Uint8Array(65);
  raw[0] = 4;
  raw[1] = 9;
  return bufferToUrlBase64(raw.buffer);
}

function memoryStorage(seed = {}) {
  const data = { ...seed };
  return {
    getItem(key) {
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null;
    },
    setItem(key, value) {
      data[key] = String(value);
    },
    removeItem(key) {
      delete data[key];
    },
  };
}

function subscription(endpoint = 'https://push.example/device') {
  const p256dh = new Uint8Array(65);
  p256dh[0] = 4;
  const auth = new Uint8Array(16).fill(7);
  return {
    endpoint,
    getKey(name) {
      return (name === 'auth' ? auth : p256dh).buffer;
    },
    async unsubscribe() {
      this.unsubscribed = true;
    },
  };
}

function installEnv({
  permission = 'default',
  configured = true,
  endpoints = [],
  allFinishes = false,
  existing = null,
} = {}) {
  const calls = {
    permission: 0,
    save: null,
    deleted: null,
    pref: null,
    subscribe: null,
  };
  const notification = {
    permission,
    async requestPermission() {
      calls.permission += 1;
      this.permission = 'granted';
      return 'granted';
    },
  };
  const sub = existing || subscription();
  const registration = {
    pushManager: {
      async getSubscription() {
        return registration.pushManager.current || null;
      },
      async subscribe(options) {
        calls.subscribe = options;
        registration.pushManager.current = sub;
        return sub;
      },
      current: existing,
    },
  };
  const serviceWorker = {
    registration: existing ? registration : null,
    async getRegistration() {
      return this.registration;
    },
    async register() {
      this.registration = registration;
      return registration;
    },
    ready: Promise.resolve(registration),
  };
  const api = {
    async pushState() {
      return {
        configured,
        public_key: configured ? publicKey() : null,
        ready: true,
        all_finishes: allFinishes,
        endpoints: endpoints.slice(),
      };
    },
    async savePushSubscription(body) {
      calls.save = body;
      return {
        configured: true,
        public_key: publicKey(),
        ready: true,
        all_finishes: allFinishes,
        endpoints: [body.endpoint],
      };
    },
    async deletePushSubscription(endpoint) {
      calls.deleted = endpoint;
      return { endpoints: [] };
    },
    async setPushPref(body) {
      calls.pref = body;
      return { all_finishes: body.all_finishes, endpoints, configured: true, ready: true };
    },
  };
  return {
    env: {
      api,
      notification,
      serviceWorker,
      pushManager: function PushManager() {},
      storage: memoryStorage(),
    },
    calls,
    sub,
    registration,
  };
}

test('push tag matches the open-tab system notification', () => {
  const event = { kind: 'run_finished', bot_id: 2, run_id: 11, status: 'succeeded' };
  const plan = planBrowserNotification(event, {
    focusBotId: 1,
    hidden: true,
    permission: 'granted',
    enabled: true,
  });
  assert.equal(pushRunTag(2, 11), 'mybot-2-11');
  assert.equal(plan.tag, pushRunTag(event.bot_id, event.run_id));
  assert.equal(plan.path, '/2?run=11');
  assert.equal(isPushOpenPath(plan.path), true);
  assert.equal(isPushOpenPath('https://evil.example/2?run=11'), false);
  assert.equal(isPushOpenPath('/2?run=11&next=https://evil'), false);
});

test('visible client suppresses push; hidden or other origin does not', () => {
  const origin = 'https://bot.example';
  assert.equal(shouldPresentPush([
    { url: 'https://bot.example/1', visibilityState: 'visible' },
  ], origin), false);
  assert.equal(shouldPresentPush([
    { url: 'https://bot.example/1', visibilityState: 'hidden' },
  ], origin), true);
  assert.equal(shouldPresentPush([
    { url: 'https://other.example/', visibilityState: 'visible' },
  ], origin), true);
  assert.equal(shouldPresentPush([], origin), true);
});

test('application server key round-trips to 65 uncompressed bytes', () => {
  const key = publicKey();
  const bytes = urlBase64ToUint8Array(key);
  assert.equal(bytes.length, 65);
  assert.equal(bytes[0], 4);
  assert.equal(bytes[1], 9);
});

test('opt-in asks permission only after the server is configured', async () => {
  const off = installEnv({ configured: false });
  const blocked = await setOfflinePushEnabled(true, off.env);
  assert.equal(blocked.enabled, false);
  assert.equal(blocked.configured, false);
  assert.equal(off.calls.permission, 0);
  assert.equal(off.calls.subscribe, null);

  const on = installEnv();
  const enabled = await setOfflinePushEnabled(true, on.env);
  assert.equal(on.calls.permission, 1);
  assert.equal(on.calls.subscribe.userVisibleOnly, true);
  assert.equal(on.calls.subscribe.applicationServerKey.length, 65);
  assert.equal(enabled.enabled, true);
  assert.equal(enabled.permission, 'granted');
  assert.equal(on.calls.save.endpoint, 'https://push.example/device');
  assert.equal(on.calls.save.keys.p256dh.length > 20, true);
  assert.equal(on.calls.save.keys.auth.length > 10, true);
  assert.equal(on.env.storage.getItem('mybot_push_endpoint'), on.calls.save.endpoint);
});

test('turning push off unsubscribes this browser and does not prompt', async () => {
  const existing = subscription('https://push.example/phone');
  const { env, calls, sub } = installEnv({
    permission: 'granted',
    endpoints: [existing.endpoint],
    existing,
  });
  env.storage.setItem('mybot_push_endpoint', existing.endpoint);
  const next = await setOfflinePushEnabled(false, env);
  assert.equal(calls.permission, 0);
  assert.equal(sub.unsubscribed, true);
  assert.equal(calls.deleted, existing.endpoint);
  assert.equal(next.enabled, false);
  assert.equal(env.storage.getItem('mybot_push_endpoint'), null);
});

test('all finishes is a separate pref and denied permission stays quiet', async () => {
  const { env, calls } = installEnv({ permission: 'granted', endpoints: [] });
  const pref = await setPushAllFinishes(true, env);
  assert.equal(calls.pref.all_finishes, true);
  assert.equal(pref.allFinishes, true);

  const denied = installEnv({ permission: 'denied', configured: true });
  const blocked = await setOfflinePushEnabled(true, denied.env);
  assert.equal(denied.calls.permission, 0);
  assert.equal(blocked.enabled, false);
  assert.equal(blocked.permission, 'denied');
  assert.equal(offlinePushNote(blocked, { permissionDeniedNoted: true }), '');
  assert.match(offlinePushNote({ supported: false, permission: 'unsupported' }), /不支持/);
  assert.match(offlinePushNote({
    supported: true,
    configured: false,
    ready: true,
    permission: 'default',
  }), /没配置/);
});

test('read state is on only when this browser endpoint is stored', async () => {
  const existing = subscription('https://push.example/tablet');
  const { env } = installEnv({
    permission: 'granted',
    endpoints: [existing.endpoint],
    existing,
    allFinishes: true,
  });
  const on = await readOfflinePushState(env);
  assert.equal(on.enabled, true);
  assert.equal(on.allFinishes, true);

  const other = installEnv({
    permission: 'granted',
    endpoints: ['https://push.example/elsewhere'],
  });
  const off = await readOfflinePushState(other.env);
  assert.equal(off.enabled, false);
  assert.equal(off.configured, true);
});

function loadWorker(clients) {
  const shown = [];
  const opened = [];
  const messages = [];
  const navigated = [];
  const listeners = {};
  const context = {
    URL,
    self: {
      location: { origin: 'https://bot.example' },
      addEventListener(type, fn) {
        listeners[type] = fn;
      },
      registration: {
        async showNotification(title, options) {
          shown.push({ title, options });
        },
      },
      clients: {
        async matchAll() {
          return clients.map((client) => ({
            ...client,
            async focus() {
              client.focused = true;
            },
            async navigate(url) {
              navigated.push(url);
              if (client.failNavigate) throw new Error('navigate failed');
            },
            postMessage(data) {
              messages.push(data);
            },
          }));
        },
        async openWindow(url) {
          opened.push(url);
        },
      },
    },
  };
  vm.createContext(context);
  const source = readFileSync(new URL('../../public/sw.js', import.meta.url), 'utf8');
  vm.runInContext(source, context);
  return { listeners, shown, opened, messages, navigated, source };
}

async function fire(listener, event) {
  let pending = Promise.resolve();
  listener({
    ...event,
    waitUntil(promise) {
      pending = promise;
    },
  });
  await pending;
}

test('service worker shows one tagged notification and opens the run', async () => {
  const hidden = loadWorker([
    { url: 'https://bot.example/1', visibilityState: 'hidden' },
  ]);
  await fire(hidden.listeners.push, {
    data: {
      json: () => ({
        bot_id: 2,
        run_id: 11,
        status: 'succeeded',
        title: '早盘喝水',
        summary: '助手 · 已完成',
      }),
    },
  });
  assert.equal(hidden.shown.length, 1);
  assert.equal(hidden.shown[0].title, '早盘喝水');
  assert.equal(hidden.shown[0].options.body, '助手 · 已完成');
  assert.equal(hidden.shown[0].options.tag, 'mybot-2-11');
  assert.equal(hidden.shown[0].options.renotify, false);
  assert.equal(hidden.shown[0].options.data.path, '/2?run=11');
  assert.equal(JSON.stringify(hidden.shown[0]).includes('机密'), false);

  const visible = loadWorker([
    { url: 'https://bot.example/2', visibilityState: 'visible' },
  ]);
  await fire(visible.listeners.push, {
    data: {
      json: () => ({ bot_id: 2, run_id: 11, status: 'succeeded', title: '早盘喝水' }),
    },
  });
  assert.equal(visible.shown.length, 0);

  const closed = loadWorker([]);
  await fire(closed.listeners.push, {
    data: {
      json: () => ({
        bot_id: 4,
        run_id: 8,
        status: 'failed',
        summary: '早报 · 未完成',
      }),
    },
  });
  assert.equal(closed.shown[0].title, '早报');
  assert.equal(closed.shown[0].options.body, '未完成');
  assert.equal(closed.shown[0].options.tag, 'mybot-4-8');

  const page = { url: 'https://bot.example/1', visibilityState: 'hidden', failNavigate: true };
  const click = loadWorker([page]);
  await fire(click.listeners.notificationclick, {
    notification: {
      data: { botId: '2', runId: '11', path: 'https://evil.example/phish' },
      close() {},
    },
  });
  assert.deepEqual(click.navigated, ['https://bot.example/2?run=11']);
  assert.equal(click.messages.length, 1);
  assert.equal(click.messages[0].type, 'mybot-push-open');
  assert.equal(click.messages[0].path, '/2?run=11');
  assert.deepEqual(click.opened, []);

  const fresh = loadWorker([]);
  await fire(fresh.listeners.notificationclick, {
    notification: {
      data: { botId: '2', runId: '11' },
      close() {},
    },
  });
  assert.deepEqual(fresh.opened, ['https://bot.example/2?run=11']);

  const source = hidden.source;
  assert.equal(source.includes('answer'), false);
  assert.equal(source.includes('user_message'), false);
  assert.equal(source.includes("addEventListener('fetch'"), false);
  const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
  assert.match(rail, /menu\.pushOff/);
  assert.match(rail, /menu\.pushAllOff/);
  assert.match(rail, /menu\.notifyOff/);
  assert.match(rail, /setOfflinePushEnabled\(false\)/);
  assert.match(rail, /presentBrowserNotification|setBrowserNotifyEnabled/);
});

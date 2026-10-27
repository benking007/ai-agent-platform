import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
  NOTIFY_PREF_KEY,
  browserNotificationCopy,
  browserNotificationPath,
  notifyControlState,
  planBrowserNotification,
  presentBrowserNotification,
  readNotifyPref,
  setBrowserNotifyEnabled,
  showBrowserNotification,
  writeNotifyPref,
} from './browserNotify.js';

function memoryStorage(initial = {}) {
  const data = { ...initial };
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

function finish(botId, runId, extra = {}) {
  return { kind: 'run_finished', bot_id: botId, run_id: runId, status: 'succeeded', ...extra };
}

function start(botId, runId, source = 'schedule') {
  return { kind: 'run_started', bot_id: botId, run_id: runId, source, status: 'running' };
}

const ready = {
  hidden: true,
  permission: 'granted',
  enabled: true,
  focusBotId: 1,
  botName: '早报',
};

test('notification copy prefers schedule title, then summary, then bot name and status', () => {
  assert.deepEqual(browserNotificationCopy(finish(2, 11), { botName: '早报' }), {
    title: '早报',
    body: '已完成',
  });
  assert.deepEqual(
    browserNotificationCopy(finish(2, 11, { title: '  早盘喝水  ' }), { botName: '早报' }),
    { title: '早盘喝水', body: '早报 · 已完成' },
  );
  assert.deepEqual(
    browserNotificationCopy(finish(2, 11, { summary: '起来喝一口' }), { botName: '早报' }),
    { title: '早报', body: '起来喝一口' },
  );
  assert.deepEqual(
    browserNotificationCopy(
      finish(2, 11, { schedule_title: '收盘摘要', summary: '沪深都收红' }),
      { botName: '早报' },
    ),
    { title: '收盘摘要', body: '沪深都收红' },
  );
  assert.deepEqual(browserNotificationCopy(finish(2, 11, { status: 'failed' }), {}), {
    title: 'Bot',
    body: '未完成',
  });
  const long = '早'.repeat(50);
  const titled = browserNotificationCopy(finish(2, 11, { title: long }), { botName: '早报' });
  assert.equal(titled.title.length <= 42, true);
  assert.match(titled.title, /…$/);
});

test('notification path opens the bot and the run when both ids are numeric', () => {
  assert.equal(browserNotificationPath(finish(2, 11)), '/2?run=11');
  assert.equal(browserNotificationPath({ bot_id: 4, run_id: '0' }), '/4');
  assert.equal(browserNotificationPath({ bot_id: 'nope', run_id: 3 }), '');
});

test('system notification fires only for a hidden granted finish of another bot', () => {
  const event = finish(2, 11, { title: '早盘喝水' });
  const plan = planBrowserNotification(event, ready);
  assert.equal(plan.title, '早盘喝水');
  assert.equal(plan.body, '早报 · 已完成');
  assert.equal(plan.path, '/2?run=11');
  assert.equal(plan.tag, 'mybot-2-11');

  assert.equal(planBrowserNotification(event, { ...ready, enabled: false }), null);
  assert.equal(planBrowserNotification(event, { ...ready, hidden: false }), null);
  assert.equal(planBrowserNotification(event, { ...ready, permission: 'denied' }), null);
  assert.equal(planBrowserNotification(event, { ...ready, permission: 'default' }), null);
  assert.equal(planBrowserNotification(event, { ...ready, focusBotId: 2 }), null);
  assert.equal(planBrowserNotification(start(2, 11, 'schedule'), ready), null);
  assert.equal(planBrowserNotification(start(2, 11, 'wake'), ready), null);
  assert.equal(planBrowserNotification(finish(1, 9), { ...ready, focusBotId: '1' }), null);
});

test('showing a notification focuses the tab and opens the bot without requesting permission', () => {
  const calls = [];
  class FakeNotification {
    static permission = 'granted';
    constructor(title, options) {
      calls.push({ title, options });
      this.title = title;
      this.options = options;
      this.closed = false;
    }
    static requestPermission() {
      throw new Error('permission prompt is not part of the event path');
    }
    close() {
      this.closed = true;
    }
  }
  const seen = new Set();
  let focused = 0;
  let opened = '';
  const event = finish(2, 11);
  const shown = presentBrowserNotification(event, {
    ...ready,
    seen,
    notification: FakeNotification,
    focus: () => { focused += 1; },
    openPath: (path) => { opened = path; },
  });
  assert.equal(shown, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].title, '早报');
  assert.equal(calls[0].options.body, '已完成');
  assert.equal(calls[0].options.tag, 'mybot-2-11');
  const again = presentBrowserNotification(event, {
    ...ready,
    seen,
    notification: FakeNotification,
    focus: () => { focused += 1; },
    openPath: () => { opened = 'again'; },
  });
  assert.equal(again, false);
  assert.equal(calls.length, 1);

  const note = showBrowserNotification(planBrowserNotification(event, ready), {
    notification: FakeNotification,
    focus: () => { focused += 1; },
    openPath: (path) => { opened = path; },
  });
  note.onclick();
  assert.equal(focused, 1);
  assert.equal(opened, '/2?run=11');
  assert.equal(note.closed, true);
});

test('foreground, denied, and a throwing constructor do not surface an error', () => {
  class Boom {
    static permission = 'granted';
    constructor() {
      throw new Error('blocked');
    }
    static requestPermission() {
      throw new Error('should not ask');
    }
  }
  assert.equal(presentBrowserNotification(finish(2, 11), {
    ...ready,
    hidden: false,
    notification: Boom,
  }), false);
  assert.equal(presentBrowserNotification(finish(2, 11), {
    ...ready,
    permission: 'denied',
    notification: Boom,
  }), false);
  assert.equal(presentBrowserNotification(finish(2, 11), {
    ...ready,
    notification: Boom,
  }), false);
});

test('permission is requested only when settings turns notifications on', async () => {
  const storage = memoryStorage();
  let asks = 0;
  const pending = {
    permission: 'default',
    requestPermission() {
      asks += 1;
      this.permission = 'granted';
      return Promise.resolve('granted');
    },
  };
  assert.equal(readNotifyPref(storage), false);
  assert.deepEqual(notifyControlState({ storage, notification: pending }), {
    enabled: false,
    permission: 'default',
  });

  const off = await setBrowserNotifyEnabled(false, { storage, notification: pending });
  assert.equal(asks, 0);
  assert.equal(off.enabled, false);

  const on = await setBrowserNotifyEnabled(true, { storage, notification: pending });
  assert.equal(asks, 1);
  assert.deepEqual(on, { enabled: true, permission: 'granted' });
  assert.equal(storage.getItem(NOTIFY_PREF_KEY), '1');

  const again = await setBrowserNotifyEnabled(true, { storage, notification: pending });
  assert.equal(asks, 1);
  assert.equal(again.enabled, true);

  const closed = await setBrowserNotifyEnabled(false, { storage, notification: pending });
  assert.equal(asks, 1);
  assert.equal(closed.enabled, false);
  assert.equal(readNotifyPref(storage), false);

  const denied = {
    permission: 'denied',
    requestPermission() {
      asks += 1;
      return Promise.resolve('denied');
    },
  };
  const blocked = await setBrowserNotifyEnabled(true, { storage, notification: denied });
  assert.equal(asks, 1);
  assert.deepEqual(blocked, { enabled: false, permission: 'denied' });
  assert.equal(readNotifyPref(storage), false);

  const broken = {
    permission: 'default',
    requestPermission() {
      return Promise.reject(new Error('no prompt'));
    },
  };
  const failed = await setBrowserNotifyEnabled(true, { storage, notification: broken });
  assert.equal(failed.enabled, false);
  assert.equal(failed.permission, 'default');

  writeNotifyPref(true, storage);
  const unsupported = await setBrowserNotifyEnabled(true, {
    storage,
    notification: undefined,
  });
  assert.equal(unsupported.enabled, false);
  assert.equal(unsupported.permission, 'unsupported');
});

test('requestPermission stays inside the settings helper', () => {
  const helper = readFileSync(new URL('./browserNotify.js', import.meta.url), 'utf8');
  const provider = readFileSync(new URL('../components/BotActivityProvider.jsx', import.meta.url), 'utf8');
  const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(helper, /requestPermission/);
  assert.match(helper, /async function setBrowserNotifyEnabled/);
  assert.equal(provider.includes('requestPermission'), false);
  assert.equal(rail.includes('requestPermission'), false);
  assert.match(rail, /setBrowserNotifyEnabled/);
  assert.equal(app.includes('requestPermission'), false);
  assert.equal(chat.includes('requestPermission'), false);
  assert.match(provider, /presentBrowserNotification/);
});

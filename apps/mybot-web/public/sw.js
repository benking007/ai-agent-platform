/* mybot 关页推送。不拦截 fetch，避免影响页面自己的请求。
   通知 tag 与页内系统通知相同：mybot-{botId}-{runId}。
   已经有可见标签时不弹，留给侧栏；页面隐藏或已经关掉才展示。
*/

function clip(value, limit) {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  if (!text) return '';
  if (text.length <= limit) return text;
  return `${text.slice(0, Math.max(1, limit - 1)).trim()}…`;
}

function statusLabel(status) {
  const value = String(status || '').toLowerCase();
  if (value === 'succeeded' || value === 'success' || value === 'partial') return '已完成';
  if (value === 'failed' || value === 'error') return '未完成';
  if (value === 'cancelled' || value === 'canceled') return '已取消';
  return '有新动态';
}

function numericId(value) {
  const text = String(value ?? '');
  return /^[1-9]\d*$/.test(text) ? text : '';
}

function openPath(data) {
  const botId = numericId(data?.botId ?? data?.bot_id);
  if (!botId) return '';
  const runId = numericId(data?.runId ?? data?.run_id);
  if (runId) return `/${botId}?run=${runId}`;
  return `/${botId}`;
}

function runTag(data) {
  const botId = numericId(data?.bot_id);
  const runId = numericId(data?.run_id);
  if (!botId || !runId) return '';
  return `mybot-${botId}-${runId}`;
}

function notificationCopy(data) {
  const title = clip(data?.title, 42);
  const summary = clip(data?.summary, 80);
  const status = statusLabel(data?.status);
  if (title) return { title, body: summary || status };
  if (summary) {
    const parts = summary.split(' · ');
    if (parts.length >= 2 && parts[0]) {
      return {
        title: clip(parts[0], 42),
        body: clip(parts.slice(1).join(' · '), 80) || status,
      };
    }
    return { title: 'MyBot', body: summary };
  }
  return { title: 'MyBot', body: status };
}

function pageIsVisible(clients, origin) {
  return (clients || []).some((client) => {
    if (!client || client.visibilityState !== 'visible') return false;
    try {
      return new URL(client.url).origin === origin;
    } catch {
      return false;
    }
  });
}

async function handlePush(event) {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    return;
  }
  const tag = runTag(data);
  const path = openPath(data);
  if (!tag || !path) return;
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  if (pageIsVisible(windows, self.location.origin)) return;
  const copy = notificationCopy(data);
  await self.registration.showNotification(copy.title, {
    body: copy.body,
    tag,
    renotify: false,
    data: {
      botId: String(data.bot_id),
      runId: String(data.run_id),
      path,
    },
  });
}

async function handleClick(event) {
  try {
    event.notification?.close?.();
  } catch {
    /* 系统通知可以自己关掉 */
  }
  const path = openPath(event.notification?.data || {});
  if (!path) return;
  const target = new URL(path, self.location.origin);
  if (target.origin !== self.location.origin) return;
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const client = (windows || []).find((item) => {
    try {
      return new URL(item.url).origin === self.location.origin;
    } catch {
      return false;
    }
  });
  if (client) {
    try {
      await client.focus();
    } catch {
      /* 聚焦失败仍尝试打开对应回合 */
    }
    let navigated = false;
    if (typeof client.navigate === 'function') {
      try {
        await client.navigate(target.href);
        navigated = true;
      } catch {
        navigated = false;
      }
    }
    if (!navigated) {
      try {
        client.postMessage({ type: 'mybot-push-open', path });
      } catch {
        /* 页面不收消息时，用户仍可从新窗口进入 */
      }
    }
    return;
  }
  await self.clients.openWindow(target.href);
}

self.addEventListener('push', (event) => {
  event.waitUntil(handlePush(event));
});

self.addEventListener('notificationclick', (event) => {
  event.waitUntil(handleClick(event));
});

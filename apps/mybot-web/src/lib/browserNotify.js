/**
 * 标签页还在、但已经切到后台时的系统通知。
 * 权限只在设置里显式打开时申请。事件路径只构造 Notification，不再弹权限框。
 * 文案优先用定时任务标题，其次短摘要；都没有时用 bot 名加状态。
 */
import { shouldSignalBrowserNotification } from './botActivity.js';
import { translate } from './i18n.js';
import { pushRunTag } from './webPush.js';

export const NOTIFY_PREF_KEY = 'mybot_browser_notify';

const TITLE_LIMIT = 42;
const BODY_LIMIT = 80;

function clip(value, limit) {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  if (!text) return '';
  if (text.length <= limit) return text;
  return `${text.slice(0, Math.max(1, limit - 1)).trim()}…`;
}

export function finishStatusLabel(status) {
  const value = String(status || '').toLowerCase();
  if (value === 'succeeded' || value === 'success' || value === 'partial') return translate('notify.done');
  if (value === 'failed' || value === 'error') return translate('notify.incomplete');
  if (value === 'cancelled' || value === 'canceled') return translate('chat.cancelled');
  return translate('notify.update');
}

export function readNotifyPref(storage = globalThis.localStorage) {
  try {
    return storage?.getItem(NOTIFY_PREF_KEY) === '1';
  } catch {
    return false;
  }
}

export function writeNotifyPref(on, storage = globalThis.localStorage) {
  try {
    if (!storage) return;
    if (on) storage.setItem(NOTIFY_PREF_KEY, '1');
    else storage.removeItem(NOTIFY_PREF_KEY);
  } catch {
    /* 隐私模式写不进偏好时，当作未开启 */
  }
}

export function notificationPermission(notification = globalThis.Notification) {
  if (notification == null) return 'unsupported';
  const value = notification.permission;
  if (value === 'granted' || value === 'denied' || value === 'default') return value;
  if (typeof notification !== 'function') return 'unsupported';
  return 'default';
}

export function pageIsHidden(doc = globalThis.document) {
  if (!doc) return false;
  if (typeof doc.hidden === 'boolean') return doc.hidden;
  return doc.visibilityState === 'hidden';
}

export function notifyControlState({
  storage = globalThis.localStorage,
  notification = globalThis.Notification,
} = {}) {
  const permission = notificationPermission(notification);
  return {
    enabled: readNotifyPref(storage) && permission === 'granted',
    permission,
  };
}

function normalizePermission(value, notification) {
  if (value === 'granted' || value === 'denied' || value === 'default') return value;
  return notificationPermission(notification);
}

/**
 * 设置里的开关。只有用户打开、且浏览器仍是 default 时才 requestPermission。
 * 拒绝、不支持、或用户关闭，都不抛错。
 */
export async function setBrowserNotifyEnabled(on, {
  storage = globalThis.localStorage,
  notification = globalThis.Notification,
} = {}) {
  if (!on) {
    writeNotifyPref(false, storage);
    return notifyControlState({ storage, notification });
  }
  const current = notificationPermission(notification);
  if (current === 'granted') {
    writeNotifyPref(true, storage);
    return { enabled: true, permission: 'granted' };
  }
  if (current !== 'default' || typeof notification?.requestPermission !== 'function') {
    writeNotifyPref(false, storage);
    return { enabled: false, permission: current };
  }
  let next = current;
  try {
    next = normalizePermission(await notification.requestPermission(), notification);
  } catch {
    next = notificationPermission(notification);
  }
  const granted = next === 'granted';
  writeNotifyPref(granted, storage);
  return { enabled: granted, permission: next };
}

export function browserNotificationCopy(event, { botName = '' } = {}) {
  const scheduleTitle = clip(event?.title || event?.schedule_title, TITLE_LIMIT);
  const summary = clip(event?.summary, BODY_LIMIT);
  const name = clip(botName, TITLE_LIMIT) || 'Bot';
  const status = finishStatusLabel(event?.status);
  if (scheduleTitle) {
    return {
      title: scheduleTitle,
      body: summary || `${name} · ${status}`,
    };
  }
  if (summary) return { title: name, body: summary };
  return { title: name, body: status };
}

export function browserNotificationPath(event) {
  const botId = String(event?.bot_id ?? '');
  if (!/^[1-9]\d*$/.test(botId)) return '';
  const runId = String(event?.run_id ?? '');
  if (/^[1-9]\d*$/.test(runId)) return `/${botId}?run=${runId}`;
  return `/${botId}`;
}

export function planBrowserNotification(event, {
  focusBotId = null,
  hidden = false,
  permission = 'default',
  enabled = false,
  botName = '',
} = {}) {
  if (!enabled) return null;
  if (!shouldSignalBrowserNotification(event, { focusBotId, hidden, permission })) return null;
  const path = browserNotificationPath(event);
  if (!path) return null;
  const copy = browserNotificationCopy(event, { botName });
  const botId = String(event.bot_id);
  const runId = String(event.run_id);
  return {
    title: copy.title,
    body: copy.body,
    tag: pushRunTag(botId, runId),
    path,
    botId,
    runId,
  };
}

function rememberSeen(seen, tag) {
  seen.add(tag);
  if (seen.size <= 200) return;
  const oldest = seen.values().next().value;
  if (oldest != null) seen.delete(oldest);
}

export function showBrowserNotification(plan, {
  notification = globalThis.Notification,
  focus = () => {
    try {
      globalThis.window?.focus?.();
    } catch {
      /* 浏览器可以拒绝把后台标签拉到前台 */
    }
  },
  openPath = () => {},
} = {}) {
  if (!plan || typeof notification !== 'function') return null;
  let note;
  try {
    note = new notification(plan.title, {
      body: plan.body,
      tag: plan.tag,
    });
  } catch {
    return null;
  }
  if (!note || typeof note !== 'object') return null;
  note.onclick = (clickEvent) => {
    try {
      clickEvent?.preventDefault?.();
    } catch {
      /* 没有事件对象时仍然继续聚焦 */
    }
    try {
      focus();
    } catch {
      /* 聚焦失败仍尝试打开对应 bot */
    }
    try {
      if (plan.path) openPath(plan.path);
    } catch {
      /* 路由失败不把异常抛回通知点击 */
    }
    try {
      note.close?.();
    } catch {
      /* 关闭失败可以留着系统通知 */
    }
  };
  return note;
}

/**
 * 事件到达时调用。不申请权限。同一 tag 只展示一次。
 * 返回 true 表示已经构造了通知。
 */
export function presentBrowserNotification(event, {
  focusBotId = null,
  hidden = false,
  permission = 'default',
  enabled = false,
  botName = '',
  seen = null,
  notification = globalThis.Notification,
  focus,
  openPath,
} = {}) {
  const plan = planBrowserNotification(event, {
    focusBotId,
    hidden,
    permission,
    enabled,
    botName,
  });
  if (!plan) return false;
  if (seen?.has(plan.tag)) return false;
  const note = showBrowserNotification(plan, { notification, focus, openPath });
  if (!note) return false;
  if (seen) rememberSeen(seen, plan.tag);
  return true;
}

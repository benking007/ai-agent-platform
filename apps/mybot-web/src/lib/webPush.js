/**
 * 关页后的 Web Push。只在账户菜单里显式打开时申请通知权限并 subscribe。
 * 和页内系统通知共用 tag：mybot-{botId}-{runId}，避免隐藏标签连响两次。
 */
import { mybotsApi } from '../api.js';
import { translate } from './i18n.js';

export const PUSH_ENDPOINT_KEY = 'mybot_push_endpoint';

const emptyState = {
  supported: false,
  configured: false,
  ready: true,
  enabled: false,
  allFinishes: false,
  permission: 'unsupported',
};

export function offlinePushSupported(
  nav = globalThis.navigator,
  notification = globalThis.Notification,
) {
  return Boolean(nav?.serviceWorker && globalThis.PushManager && notification);
}

export function pushRunTag(botId, runId) {
  return `mybot-${botId}-${runId}`;
}

export function isPushOpenPath(path) {
  return /^\/[1-9]\d*(?:\?run=[1-9]\d*)?$/.test(String(path || ''));
}

export function shouldPresentPush(clients, origin = '') {
  return !(clients || []).some((client) => {
    if (!client || client.visibilityState !== 'visible') return false;
    if (!origin) return true;
    try {
      return new URL(client.url).origin === origin;
    } catch {
      return false;
    }
  });
}

export function urlBase64ToUint8Array(value) {
  const text = String(value || '').replace(/-/g, '+').replace(/_/g, '/');
  const padded = text + '='.repeat((4 - (text.length % 4)) % 4);
  const raw = atob(padded);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
  return out;
}

export function bufferToUrlBase64(buffer) {
  const bytes = new Uint8Array(buffer || []);
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function storageGet(storage, key) {
  try {
    return storage?.getItem(key) || '';
  } catch {
    return '';
  }
}

function storageSet(storage, key, value) {
  try {
    if (!storage) return;
    if (value) storage.setItem(key, value);
    else storage.removeItem(key);
  } catch {
    /* 隐私模式写不进本机 endpoint 时，仍以服务端订阅为准 */
  }
}

function permissionOf(notification) {
  if (notification == null) return 'unsupported';
  const value = notification.permission;
  if (value === 'granted' || value === 'denied' || value === 'default') return value;
  return 'unsupported';
}

function runtimeOf(env = {}) {
  const notification = env.notification === undefined ? globalThis.Notification : env.notification;
  const serviceWorker = env.serviceWorker === undefined
    ? globalThis.navigator?.serviceWorker
    : env.serviceWorker;
  const pushManager = env.pushManager === undefined ? globalThis.PushManager : env.pushManager;
  return {
    api: env.api || mybotsApi,
    storage: env.storage === undefined ? globalThis.localStorage : env.storage,
    notification,
    serviceWorker,
    pushManager,
    supported: Boolean(serviceWorker && pushManager && notification),
  };
}

async function currentRegistration(serviceWorker) {
  if (!serviceWorker?.getRegistration) return null;
  try {
    return await serviceWorker.getRegistration();
  } catch {
    return null;
  }
}

async function localEndpoint(serviceWorker, storage) {
  const reg = await currentRegistration(serviceWorker);
  try {
    const endpoint = (await reg?.pushManager?.getSubscription?.())?.endpoint || '';
    if (endpoint) return endpoint;
  } catch {
    /* 读不到本地订阅时再用上次成功写入的 endpoint */
  }
  return storageGet(storage, PUSH_ENDPOINT_KEY);
}

export function offlinePushNote(state, { permissionDeniedNoted = false, language } = {}) {
  if (!state?.supported || state.permission === 'unsupported') {
    return translate('menu.pushUnsupported', {}, language);
  }
  if (state.permission === 'denied') {
    return permissionDeniedNoted ? '' : translate('menu.pushDenied', {}, language);
  }
  if (state.ready === false) return translate('menu.pushNotReady', {}, language);
  if (!state.configured) return translate('menu.pushUnconfigured', {}, language);
  return '';
}

export async function readOfflinePushState(env = {}) {
  const runtime = runtimeOf(env);
  const permission = runtime.supported ? permissionOf(runtime.notification) : 'unsupported';
  const base = { ...emptyState, supported: runtime.supported, permission };
  if (!runtime.supported) return base;
  let overview = null;
  try {
    overview = await runtime.api.pushState();
  } catch {
    return { ...base, ready: false };
  }
  const endpoint = await localEndpoint(runtime.serviceWorker, runtime.storage);
  const endpoints = Array.isArray(overview?.endpoints) ? overview.endpoints : [];
  const configured = Boolean(overview?.configured && overview?.public_key);
  const ready = overview?.ready !== false;
  return {
    supported: true,
    configured,
    ready,
    enabled: Boolean(
      configured && ready && permission === 'granted' && endpoint && endpoints.includes(endpoint),
    ),
    allFinishes: Boolean(overview?.all_finishes),
    permission,
  };
}

export async function setOfflinePushEnabled(on, env = {}) {
  const runtime = runtimeOf(env);
  const permission = runtime.supported ? permissionOf(runtime.notification) : 'unsupported';
  if (!runtime.supported) {
    return { ...emptyState, permission: 'unsupported' };
  }
  if (!on) {
    const reg = await currentRegistration(runtime.serviceWorker);
    let endpoint = storageGet(runtime.storage, PUSH_ENDPOINT_KEY);
    try {
      const sub = await reg?.pushManager?.getSubscription?.();
      if (sub?.endpoint) endpoint = sub.endpoint;
      if (sub?.unsubscribe) await sub.unsubscribe();
    } catch {
      /* 本地退订失败仍删服务端这一条 */
    }
    if (endpoint) {
      try {
        await runtime.api.deletePushSubscription(endpoint);
      } catch {
        /* 下次再关一次；退出登录不因此中断 */
      }
    }
    storageSet(runtime.storage, PUSH_ENDPOINT_KEY, '');
    const next = await readOfflinePushState(env);
    return { ...next, enabled: false };
  }

  let overview = null;
  try {
    overview = await runtime.api.pushState();
  } catch {
    return { ...emptyState, supported: true, ready: false, permission };
  }
  const configured = Boolean(overview?.configured && overview?.public_key);
  const ready = overview?.ready !== false;
  if (!configured || !ready) {
    return {
      supported: true,
      configured,
      ready,
      enabled: false,
      allFinishes: Boolean(overview?.all_finishes),
      permission,
    };
  }
  if (permission === 'denied' || permission === 'unsupported') {
    return {
      supported: true,
      configured: true,
      ready: true,
      enabled: false,
      allFinishes: Boolean(overview?.all_finishes),
      permission,
    };
  }
  let nextPermission = permission;
  if (nextPermission === 'default') {
    if (typeof runtime.notification.requestPermission !== 'function') {
      return {
        supported: true,
        configured: true,
        ready: true,
        enabled: false,
        allFinishes: Boolean(overview?.all_finishes),
        permission: 'unsupported',
      };
    }
    try {
      nextPermission = await runtime.notification.requestPermission();
    } catch {
      nextPermission = permissionOf(runtime.notification);
    }
  }
  if (nextPermission !== 'granted') {
    return {
      supported: true,
      configured: true,
      ready: true,
      enabled: false,
      allFinishes: Boolean(overview?.all_finishes),
      permission: nextPermission === 'denied' ? 'denied' : 'default',
    };
  }

  const reg = await runtime.serviceWorker.register('/sw.js', { scope: '/' });
  const readyReg = runtime.serviceWorker.ready ? await runtime.serviceWorker.ready : reg;
  const applicationServerKey = urlBase64ToUint8Array(overview.public_key);
  let sub = await readyReg.pushManager.getSubscription();
  if (!sub) {
    sub = await readyReg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey,
    });
  }
  const saved = await runtime.api.savePushSubscription({
    endpoint: sub.endpoint,
    keys: {
      p256dh: bufferToUrlBase64(sub.getKey('p256dh')),
      auth: bufferToUrlBase64(sub.getKey('auth')),
    },
  });
  storageSet(runtime.storage, PUSH_ENDPOINT_KEY, sub.endpoint);
  const endpoints = Array.isArray(saved?.endpoints) ? saved.endpoints : [];
  return {
    supported: true,
    configured: true,
    ready: saved?.ready !== false,
    enabled: endpoints.includes(sub.endpoint),
    allFinishes: Boolean(saved?.all_finishes),
    permission: 'granted',
  };
}

export async function setPushAllFinishes(on, env = {}) {
  const runtime = runtimeOf(env);
  const saved = await runtime.api.setPushPref({ all_finishes: Boolean(on) });
  const next = await readOfflinePushState(env);
  return { ...next, allFinishes: Boolean(saved?.all_finishes) };
}

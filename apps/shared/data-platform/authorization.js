const STORAGE_KEY = 'data_platform_authorization_return';
const MAX_AGE = 5 * 60 * 1000;

export function authorizationReturn(storage, now = Date.now()) {
  try {
    storage ??= globalThis.sessionStorage;
    const value = JSON.parse(storage.getItem(STORAGE_KEY) || 'null');
    if (!value || !Number.isFinite(value.createdAt) || now - value.createdAt > MAX_AGE || value.createdAt > now) return '';
    const path = value.path;
    if (typeof path !== 'string' || !path.startsWith('/data-platform/authorize?') || /[\r\n\\]/.test(path)) return '';
    return path;
  } catch {
    return '';
  }
}

export function saveAuthorizationReturn(path, storage) {
  try {
    storage ??= globalThis.sessionStorage;
    storage.setItem(STORAGE_KEY, JSON.stringify({ path, createdAt: Date.now() }));
  } catch { /* Login can still resume via router state. */ }
}

export function clearAuthorizationReturn(storage) {
  try {
    storage ??= globalThis.sessionStorage;
    storage.removeItem(STORAGE_KEY);
  } catch { /* Session storage can be disabled. */ }
}

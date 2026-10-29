/**
 * 语言和外观偏好。只写在本机 localStorage，不走后端。
 * 主题挂到 documentElement：data-theme 是解析后的 light/dark，
 * data-theme-preference 是用户选的 light/dark/system。
 */

export const LANGUAGE_STORAGE_KEY = 'mybot_lang';
export const THEME_STORAGE_KEY = 'mybot_theme';

const THEME_COLOR = {
  light: '#f3f4f6',
  dark: '#101114',
};

export function normalizeLanguage(value) {
  return value === 'en' ? 'en' : 'zh';
}

export function normalizeThemePreference(value) {
  if (value === 'dark' || value === 'light' || value === 'system') return value;
  return 'light';
}

function storageGet(storage, key) {
  try {
    return storage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function storageSet(storage, key, value) {
  try {
    storage?.setItem(key, value);
  } catch {
    /* 隐私模式写不进时，当次会话仍用内存里的选择 */
  }
}

export function readLanguage(storage = globalThis.localStorage) {
  const value = storageGet(storage, LANGUAGE_STORAGE_KEY);
  return value === 'en' || value === 'zh' ? value : 'zh';
}

export function writeLanguage(language, storage = globalThis.localStorage) {
  storageSet(storage, LANGUAGE_STORAGE_KEY, normalizeLanguage(language));
}

export function readThemePreference(storage = globalThis.localStorage) {
  return normalizeThemePreference(storageGet(storage, THEME_STORAGE_KEY));
}

export function writeThemePreference(preference, storage = globalThis.localStorage) {
  storageSet(storage, THEME_STORAGE_KEY, normalizeThemePreference(preference));
}

export function resolveTheme(preference, systemDark) {
  const pref = normalizeThemePreference(preference);
  if (pref === 'dark') return 'dark';
  if (pref === 'light') return 'light';
  return systemDark ? 'dark' : 'light';
}

export function systemPrefersDark(matchMedia = globalThis.matchMedia) {
  if (typeof matchMedia !== 'function') return false;
  try {
    return Boolean(matchMedia('(prefers-color-scheme: dark)')?.matches);
  } catch {
    return false;
  }
}

export function applyDocumentLanguage(language, document = globalThis.document) {
  const lang = normalizeLanguage(language);
  const root = document?.documentElement;
  if (root) root.lang = lang === 'en' ? 'en' : 'zh-CN';
  if (document) {
    const title = lang === 'en'
      ? 'InvstBot · AI investing assistant'
      : 'InvstBot · AI 理财机器人';
    const description = lang === 'en'
      ? 'InvstBot is an AI investing assistant that helps you read products, sort assets, spot ideas, and keep an eye on investments'
      : 'InvstBot 是一款 AI 理财助手，用 AI 帮你看懂产品、理清资产、发现机会，帮你盯住投资';
    if (typeof document.title === 'string') document.title = title;
    const meta = typeof document.querySelector === 'function'
      ? document.querySelector('meta[name="description"]')
      : null;
    meta?.setAttribute?.('content', description);
  }
  return lang;
}

export function applyDocumentTheme(preference, {
  document = globalThis.document,
  matchMedia = globalThis.matchMedia,
} = {}) {
  const pref = normalizeThemePreference(preference);
  const resolved = resolveTheme(pref, systemPrefersDark(matchMedia));
  const root = document?.documentElement;
  if (root) {
    if (root.dataset) {
      root.dataset.theme = resolved;
      root.dataset.themePreference = pref;
    }
    if (root.style) root.style.colorScheme = resolved;
  }
  if (typeof document?.querySelector === 'function') {
    const meta = document.querySelector('meta[name="theme-color"]');
    meta?.setAttribute?.('content', THEME_COLOR[resolved]);
  }
  return { preference: pref, resolved };
}

/**
 * 只有「跟随系统」才订阅 prefers-color-scheme。
 * onChange 收到解析后的 light 或 dark。返回取消订阅。
 */
export function subscribeSystemTheme(preference, onChange, matchMedia = globalThis.matchMedia) {
  if (normalizeThemePreference(preference) !== 'system') return () => {};
  if (typeof matchMedia !== 'function' || typeof onChange !== 'function') return () => {};
  let query;
  try {
    query = matchMedia('(prefers-color-scheme: dark)');
  } catch {
    return () => {};
  }
  if (!query) return () => {};
  const listener = (event) => {
    const matches = typeof event?.matches === 'boolean' ? event.matches : Boolean(query.matches);
    onChange(resolveTheme('system', matches));
  };
  if (typeof query.addEventListener === 'function') {
    query.addEventListener('change', listener);
    return () => query.removeEventListener('change', listener);
  }
  if (typeof query.addListener === 'function') {
    query.addListener(listener);
    return () => query.removeListener(listener);
  }
  return () => {};
}

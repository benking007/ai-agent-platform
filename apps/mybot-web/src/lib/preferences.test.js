import assert from 'node:assert/strict';
import test from 'node:test';
import {
  LANGUAGE_STORAGE_KEY,
  THEME_STORAGE_KEY,
  applyDocumentTheme,
  readLanguage,
  readThemePreference,
  resolveTheme,
  subscribeSystemTheme,
  writeLanguage,
  writeThemePreference,
} from './preferences.js';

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

test('theme and language persist in localStorage', () => {
  const storage = memoryStorage();
  assert.equal(readThemePreference(storage), 'light');
  assert.equal(readLanguage(storage), 'zh');

  writeThemePreference('system', storage);
  writeLanguage('en', storage);
  assert.equal(storage.getItem(THEME_STORAGE_KEY), 'system');
  assert.equal(storage.getItem(LANGUAGE_STORAGE_KEY), 'en');
  assert.equal(readThemePreference(storage), 'system');
  assert.equal(readLanguage(storage), 'en');

  writeThemePreference('dark', storage);
  assert.equal(readThemePreference(storage), 'dark');
  writeThemePreference('light', storage);
  assert.equal(readThemePreference(storage), 'light');

  writeThemePreference('nope', storage);
  assert.equal(readThemePreference(storage), 'light');
  writeLanguage('fr', storage);
  assert.equal(readLanguage(storage), 'zh');
  assert.equal(storage.getItem(LANGUAGE_STORAGE_KEY), 'zh');
});

test('system preference resolves from prefers-color-scheme and explicit choices do not', () => {
  assert.equal(resolveTheme('system', true), 'dark');
  assert.equal(resolveTheme('system', false), 'light');
  assert.equal(resolveTheme('light', true), 'light');
  assert.equal(resolveTheme('dark', false), 'dark');
  assert.equal(resolveTheme('bogus', true), 'light');
});

test('resolved theme is mounted on the document element', () => {
  const root = { dataset: {}, style: {} };
  const meta = {
    content: '',
    setAttribute(name, value) {
      if (name === 'content') this.content = value;
    },
  };
  const document = {
    documentElement: root,
    querySelector(selector) {
      assert.equal(selector, 'meta[name="theme-color"]');
      return meta;
    },
  };
  const darkMedia = () => ({ matches: true });
  const lightMedia = () => ({ matches: false });

  let applied = applyDocumentTheme('system', { document, matchMedia: darkMedia });
  assert.deepEqual(applied, { preference: 'system', resolved: 'dark' });
  assert.equal(root.dataset.theme, 'dark');
  assert.equal(root.dataset.themePreference, 'system');
  assert.equal(root.style.colorScheme, 'dark');
  assert.equal(meta.content, '#101114');

  applied = applyDocumentTheme('system', { document, matchMedia: lightMedia });
  assert.equal(applied.resolved, 'light');
  assert.equal(root.dataset.theme, 'light');
  assert.equal(root.dataset.themePreference, 'system');
  assert.equal(root.style.colorScheme, 'light');
  assert.equal(meta.content, '#f3f4f6');

  applyDocumentTheme('dark', { document, matchMedia: lightMedia });
  assert.equal(root.dataset.theme, 'dark');
  assert.equal(root.dataset.themePreference, 'dark');

  applyDocumentTheme('light', { document, matchMedia: darkMedia });
  assert.equal(root.dataset.theme, 'light');
  assert.equal(root.dataset.themePreference, 'light');
  assert.equal(root.style.colorScheme, 'light');
});

test('follow-system listens for prefers-color-scheme and fixed themes do not', () => {
  const listeners = [];
  const query = {
    matches: false,
    addEventListener(type, fn) {
      assert.equal(type, 'change');
      listeners.push(fn);
    },
    removeEventListener(type, fn) {
      assert.equal(type, 'change');
      const index = listeners.indexOf(fn);
      if (index >= 0) listeners.splice(index, 1);
    },
  };
  let queries = 0;
  const matchMedia = (value) => {
    queries += 1;
    assert.equal(value, '(prefers-color-scheme: dark)');
    return query;
  };
  const seen = [];
  const stop = subscribeSystemTheme('system', (theme) => seen.push(theme), matchMedia);
  assert.equal(queries, 1);
  assert.equal(listeners.length, 1);
  listeners[0]({ matches: true });
  listeners[0]({ matches: false });
  assert.deepEqual(seen, ['dark', 'light']);
  stop();
  assert.equal(listeners.length, 0);

  let fixedQueries = 0;
  const fixedMedia = () => {
    fixedQueries += 1;
    return query;
  };
  const stopLight = subscribeSystemTheme('light', () => seen.push('nope'), fixedMedia);
  const stopDark = subscribeSystemTheme('dark', () => seen.push('nope'), fixedMedia);
  assert.equal(fixedQueries, 0);
  stopLight();
  stopDark();
  assert.deepEqual(seen, ['dark', 'light']);
});

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { ICON_SHAPES } from './botIcon.js';
import { composerPlaceholder } from './composer.js';
import {
  dictionaries,
  localizeChrome,
  setActiveLanguage,
  translate,
} from './i18n.js';
import { offlinePushNote } from './webPush.js';

const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const provider = readFileSync(new URL('../components/PreferencesProvider.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
const html = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
const main = readFileSync(new URL('../main.jsx', import.meta.url), 'utf8');

test('zh and en dictionaries cover the same shell keys', () => {
  const zhKeys = Object.keys(dictionaries.zh).sort();
  const enKeys = Object.keys(dictionaries.en).sort();
  assert.deepEqual(enKeys, zhKeys);
  for (const key of zhKeys) {
    assert.ok(dictionaries.zh[key].trim(), key);
    assert.ok(dictionaries.en[key].trim(), key);
  }
  for (const shape of ICON_SHAPES) {
    assert.equal(dictionaries.zh[`shape.${shape.id}`], shape.label);
    assert.ok(dictionaries.en[`shape.${shape.id}`]);
  }
});

test('language switch changes shell copy and Chinese stays the default', () => {
  setActiveLanguage(null);
  try {
    assert.equal(translate('menu.account'), '我的');
    assert.equal(translate('menu.appearance'), '外观');
    assert.equal(translate('menu.themeLight'), '浅色');
    assert.equal(translate('menu.themeDark'), '深色');
    assert.equal(translate('menu.themeSystem'), '跟随系统');
    assert.equal(translate('menu.langZh', {}, 'en'), '中文');
    assert.equal(translate('menu.langEn', {}, 'zh'), 'English');
    assert.equal(translate('composer.messageTo', { name: 'Ada' }, 'en'), 'Message Ada');
    assert.equal(translate('composer.sendMessage', {}, 'en'), 'Send a message');
    assert.equal(composerPlaceholder({ botName: '牛马', suggestion: '' }), '给牛马发消息');
    assert.equal(composerPlaceholder({ suggestion: '', language: 'en' }), 'Send a message');
    assert.equal(localizeChrome('正在思考', 'en'), 'Thinking');
    assert.equal(localizeChrome('正在思考', 'zh'), '正在思考');
    assert.equal(localizeChrome('自定义模型句子', 'en'), '自定义模型句子');
    setActiveLanguage('en');
    assert.equal(translate('menu.logout'), 'Log out');
    assert.match(offlinePushNote({ supported: false, permission: 'unsupported' }), /cannot push/i);
    setActiveLanguage('zh');
    assert.equal(translate('menu.logout'), '退出登录');
    assert.match(offlinePushNote({ supported: false, permission: 'unsupported' }), /不支持/);
    assert.match(offlinePushNote({
      supported: true,
      configured: false,
      ready: true,
      permission: 'default',
    }), /没配置/);
  } finally {
    setActiveLanguage(null);
  }
});

test('account menu wires language, three themes, and system listening', () => {
  assert.match(rail, /value: 'zh'/);
  assert.match(rail, /value: 'en'/);
  assert.match(rail, /value: 'light'/);
  assert.match(rail, /value: 'dark'/);
  assert.match(rail, /value: 'system'/);
  assert.match(rail, /role="radiogroup"/);
  assert.match(rail, /setLanguage/);
  assert.match(rail, /setThemePreference/);
  assert.match(rail, /data-rail="account"/);
  assert.match(rail, /menu\.language/);
  assert.match(rail, /menu\.appearance/);
  assert.match(provider, /subscribeSystemTheme/);
  assert.match(provider, /applyDocumentTheme/);
  assert.match(provider, /writeLanguage/);
  assert.match(provider, /writeThemePreference/);
  assert.match(main, /PreferencesProvider/);
  assert.match(main, /applyDocumentTheme\(readThemePreference\(\)\)/);
  assert.match(css, /html\[data-theme="dark"\]/);
  assert.match(css, /html\[data-theme="light"\]/);
  assert.match(css, /color-scheme:\s*dark/);
  assert.match(css, /color-scheme:\s*light/);
  assert.match(html, /mybot_theme/);
  assert.match(html, /mybot_lang/);
  assert.match(html, /prefers-color-scheme: dark/);
  assert.match(html, /dataset\.theme/);
  assert.match(html, /themePreference/);
});

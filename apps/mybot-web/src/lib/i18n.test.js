import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { ICON_SHAPES } from './botIcon.js';
import { composerPlaceholder } from './composer.js';
import { connectorActionLabel, connectorErrorCopy } from './connectorCopy.js';
import {
  dictionaries,
  localizeChrome,
  setActiveLanguage,
  translate,
} from './i18n.js';
import { libraryDayLabel } from './libraryDays.js';
import { libraryTypeLabel } from './libraryPresentation.js';
import { formatScheduleLabel, proposalStatusHint } from './thread.js';
import { peerThreadLabel } from './peerThread.js';
import { offlinePushNote } from './webPush.js';

const market = readFileSync(new URL('../components/ConnectorMarket.jsx', import.meta.url), 'utf8');
const memos = readFileSync(new URL('../pages/manage/MemoList.jsx', import.meta.url), 'utf8');
const schedules = readFileSync(new URL('../pages/manage/ScheduleList.jsx', import.meta.url), 'utf8');
const library = readFileSync(new URL('../pages/manage/LibraryList.jsx', import.meta.url), 'utf8');
const history = readFileSync(new URL('../components/AnalysisHistoryDialog.jsx', import.meta.url), 'utf8');
const viewers = readFileSync(new URL('../pages/manage/LibraryViewers.jsx', import.meta.url), 'utf8');

const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const settings = readFileSync(new URL('../components/SettingsDialog.jsx', import.meta.url), 'utf8');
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
    assert.equal(localizeChrome('这次没有完成。', 'zh'), '这次暂时无法回复，请稍后再试。');
    assert.equal(localizeChrome('这次暂时无法回复，请稍后再试。', 'en'), 'Unable to reply right now. Please try again later.');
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

test('account settings wire language, three themes, and system listening', () => {
  for (const value of ['zh', 'en', 'light', 'dark', 'system']) assert.ok(settings.includes(`value="${value}"`));
  assert.match(settings, /aria-label=\{text\('language'\)\}/);
  assert.match(settings, /aria-label=\{text\('theme'\)\}/);
  assert.match(settings, /setLanguage\(event\.target\.value\)/);
  assert.match(settings, /setThemePreference\(event\.target\.value\)/);
  assert.match(rail, /data-rail="account"/);
  assert.match(rail, /SettingsDialog/);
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

test('market, manage pages, tools, and delivery labels follow the language', () => {
  for (const source of [market, memos, schedules, library, history, viewers]) {
    assert.match(source, /useTranslation/);
  }
  assert.match(market, /connectors\.title/);
  assert.match(market, /connectors\.apiKey/);
  assert.match(market, /connectors\.mcpKey/);
  assert.equal(market.includes("return 'API key'"), false);
  assert.equal(market.includes("'MCP key'"), false);
  assert.match(memos, /memo\.emptyTitle/);
  assert.match(schedules, /schedule\.advanced/);
  assert.match(library, /library\.emptyHint/);
  assert.match(history, /manage\.analysisHistory/);
  assert.match(viewers, /library\.officeNote/);
  const now = new Date('2026-10-27T08:00:00Z');
  setActiveLanguage(null);
  try {
    assert.equal(translate('chat.tocHeading'), '目录');
    assert.equal(translate('chat.onThisPage'), '本页目录');
    assert.equal(translate('connectors.apiKey'), 'API key');
    assert.equal(connectorActionLabel({ auth: 'token', availability: 'stub' }), '即将推出');
    assert.equal(libraryTypeLabel('link'), '页面');
    assert.equal(peerThreadLabel({ kind: 'brief' }), '派发简报');
    assert.equal(
      formatScheduleLabel({ schedule_type: 'daily', schedule_value: '09:00', timezone: 'Asia/Shanghai' }),
      '每天 09:00 · Asia/Shanghai',
    );
    assert.equal(localizeChrome('查询行情', 'en'), 'Checking quotes');
    setActiveLanguage('en');
    assert.equal(connectorActionLabel({ auth: 'oauth', availability: 'stub' }), 'Connect');
    assert.match(connectorErrorCopy('access_denied'), /declined/i);
    assert.equal(libraryTypeLabel('image'), 'Image');
    assert.equal(libraryDayLabel('2026-10-27 01:00:00', now), 'Today');
    assert.equal(peerThreadLabel({ kind: 'progress' }), 'Progress');
    assert.equal(peerThreadLabel({ kind: 'readout' }), 'Readout');
    assert.equal(
      formatScheduleLabel({ schedule_type: 'interval', schedule_value: '15m', timezone: 'Asia/Shanghai' }),
      'Every 15m · Asia/Shanghai',
    );
    assert.match(proposalStatusHint({ status: 'failed', rejectedReason: 'quota' }), /quota/);
    assert.equal(translate('chat.tocHeading'), 'Contents');
    assert.equal(translate('chat.onThisPage'), 'On this page');
    assert.equal(translate('connectors.apiKey'), 'API key');
    assert.equal(translate('connectors.mcpKey'), 'MCP key');
    assert.equal(translate('memo.emptyTitle'), 'No notes yet');
    assert.equal(translate('expert.empty'), 'No expert analyses yet');
    assert.equal(localizeChrome('正在查询数据'), 'Looking up data');
    assert.equal(localizeChrome('到价提醒'), 'Price alert');
  } finally {
    setActiveLanguage(null);
  }
});

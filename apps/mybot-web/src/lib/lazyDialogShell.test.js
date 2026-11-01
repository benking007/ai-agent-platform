import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const lazyDialog = readFileSync(new URL('../components/LazyDialog.jsx', import.meta.url), 'utf8');
const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
const searchShell = readFileSync(new URL('../components/GlobalSearchLoadingShell.jsx', import.meta.url), 'utf8');
const settingsShell = readFileSync(new URL('../components/SettingsLoadingShell.jsx', import.meta.url), 'utf8');
const featureShell = readFileSync(new URL('../components/FeatureDialogLoadingShell.jsx', import.meta.url), 'utf8');
const searchCss = readFileSync(new URL('../components/globalSearch.css', import.meta.url), 'utf8');
const settingsCss = readFileSync(new URL('../settings.css', import.meta.url), 'utf8');
const investment = readFileSync(new URL('../features/investment/InvestmentSidebar.jsx', import.meta.url), 'utf8');
const manage = readFileSync(new URL('../pages/manage/BotManageHome.jsx', import.meta.url), 'utf8');

test('global search lazy load uses the same dialog shell width as the real dialog', () => {
  assert.match(lazyDialog, /Fallback/);
  assert.match(rail, /Fallback=\{GlobalSearchLoadingShell\}/);
  assert.match(searchShell, /className="global-search-dialog"/);
  assert.match(searchCss, /\.global-search-dialog \{[^}]*width: min\(700px, 100%\)/);
});

test('settings lazy load reuses SettingsModalFrame instead of wide FeatureDialog', () => {
  assert.match(rail, /Fallback=\{SettingsLoadingShell\}/);
  assert.match(settingsShell, /SettingsModalFrame/);
  assert.match(settingsCss, /\.settings-modal \{[^}]*width: min\(100%, 1020px\)/);
  assert.match(rail, /onPointerEnter=\{\(\) => \{ void loadSettingsDialog\(\); \}\}/);
});

test('narrow FeatureDialog lazy loads use matching class shells', () => {
  assert.match(featureShell, /featureDialogShell/);
  assert.match(investment, /investment-watchlist-dialog.*wide: true/);
  assert.match(investment, /investment-profile-dialog/);
  assert.match(manage, /bot-skills-dialog.*wide: true/);
});

test('search prefetch starts loading the dialog chunk before click', () => {
  assert.match(rail, /onPointerEnter=\{\(\) => \{ void loadGlobalSearchDialog\(\); \}\}/);
});

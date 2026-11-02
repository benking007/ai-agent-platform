import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

const lazyDialog = read('../components/LazyDialog.jsx');
const shells = read('../components/lazyDialogShells.js');
const rail = read('../components/BotRail.jsx');
const instrumentDetails = read('../features/investment/InstrumentDetailsProvider.jsx');
const investment = read('../features/investment/InvestmentSidebar.jsx');
const manage = read('../pages/manage/BotManageHome.jsx');
const agreement = read('../pages/manage/BotWorkAgreement.jsx');
const schedule = read('../pages/manage/ScheduleList.jsx');
const watchlist = read('../features/investment/WatchlistDialog.jsx');
const skills = read('../features/skills/SkillsDialog.jsx');
const channels = read('../features/automations/components/ChannelsDialog.jsx');
const investmentCss = read('../features/investment/styles.css');
const skillsCss = read('../features/skills/styles.css');
const profileShell = read('../features/investment/InvestmentProfileLoadingShell.jsx');
const watchlistShell = read('../features/investment/InvestmentWatchlistLoadingShell.jsx');
const settingsShell = read('../components/SettingsLoadingShell.jsx');
const preferencesDialog = read('../features/investment/PreferencesDialog.jsx');
const settingsDialog = read('../components/SettingsDialog.jsx');

/** Every LazyDialog mount site in mybot-web and its first-paint shell strategy. */
const AUDIT = [
  {
    name: 'BotRail · global search',
    source: rail,
    load: 'loadGlobalSearchDialog',
    fallback: 'globalSearchLoadingShell',
    realWidth: 'global-search-dialog 700px',
  },
  {
    name: 'BotRail · account settings',
    source: rail,
    load: 'loadSettingsDialog',
    fallback: 'settingsLoadingShell',
    realWidth: 'settings-modal 1020px',
  },
  {
    name: 'BotRail · notification channels',
    source: rail,
    load: 'loadChannelsDialog',
    fallback: null,
    realWidth: 'feature-dialog-wide 1360px',
  },
  {
    name: 'InvestmentSidebar · watchlist',
    source: investment,
    load: 'loadWatchlist',
    fallback: 'investmentWatchlistLoadingShell',
    realWidth: 'investment-watchlist-dialog 880px',
  },
  {
    name: 'InvestmentSidebar · preferences',
    source: investment,
    load: 'loadPreferences',
    fallback: 'investmentPreferencesLoadingShell',
    realWidth: 'investment-profile-dialog 680px',
  },
  {
    name: 'InstrumentDetailsProvider · product result',
    source: instrumentDetails,
    load: 'loadDetail',
    fallback: 'InstrumentDetailLoadingShell',
    realWidth: 'instrument-detail-dialog 1260px',
  },
  {
    name: 'BotManageHome · skills',
    source: manage,
    load: 'loadSkillsDialog',
    fallback: 'botSkillsLoadingShell',
    realWidth: 'bot-skills-dialog 1000px',
  },
  {
    name: 'BotWorkAgreement · skills',
    source: agreement,
    load: 'loadSkillsDialog',
    fallback: 'botSkillsLoadingShell',
    realWidth: 'bot-skills-dialog 1000px',
  },
  {
    name: 'ScheduleList · automation editor',
    source: schedule,
    load: 'loadAutomationEditorDialog',
    fallback: null,
    realWidth: 'feature-dialog-wide 1360px',
  },
];

test('lazy dialog audit: each entry uses a matching Fallback or intentional default wide shell', () => {
  assert.match(shells, /investment\/styles\.css/);
  assert.match(shells, /skills\/styles\.css/);
  for (const entry of AUDIT) {
    assert.match(entry.source, new RegExp(`load=\\{${entry.load}\\}|${entry.load}`));
    if (entry.fallback) {
      assert.match(entry.source, new RegExp(`Fallback=\\{${entry.fallback}\\}`));
      assert.doesNotMatch(entry.source, new RegExp(`${entry.load}[\\s\\S]{0,400}Fallback=\\{${entry.fallback}\\}[\\s\\S]{0,80}wide`));
    } else {
      const chunk = entry.source.slice(Math.max(0, entry.source.indexOf(entry.load) - 20), entry.source.indexOf(entry.load) + 280);
      assert.doesNotMatch(chunk, /Fallback=/);
    }
  }
});

test('real FeatureDialog consumers avoid wide when overlay class sets width', () => {
  assert.doesNotMatch(watchlist, /investment-watchlist-dialog" wide/);
  assert.doesNotMatch(skills, /bot-skills-dialog" wide/);
  assert.match(channels, /FeatureDialog[\s\S]* wide/);
  assert.match(investmentCss, /\.investment-watchlist-dialog \.modal-card\.feature-dialog[^}]*880px/);
  assert.match(investmentCss, /\.investment-profile-dialog \.modal-card\.feature-dialog[^}]*680px/);
  assert.match(skillsCss, /\.bot-skills-dialog \.modal-card\.feature-dialog \{[^}]*1000px/);
});

test('investment profile loading shell mirrors PreferencesDialog chrome', () => {
  assert.match(profileShell, /investment-profile-dialog/);
  assert.match(profileShell, /investment-intro/);
  assert.match(profileShell, /feature-actions|actions=\{/);
  assert.match(profileShell, /import '\.\/styles\.css'/);
  assert.match(preferencesDialog, /import '\.\/styles\.css'/);
  assert.doesNotMatch(preferencesDialog, /investment-profile-dialog" wide/);
});

test('settings-related lazy dialogs use dedicated shells (not default wide)', () => {
  assert.match(settingsShell, /SettingsModalFrame/);
  assert.match(rail, /Fallback=\{settingsLoadingShell\}/);
  assert.doesNotMatch(settingsDialog, /LazyDialog/);
  assert.match(investment, /Fallback=\{investmentPreferencesLoadingShell\}/);
  assert.match(shells, /InvestmentProfileLoadingShell/);
});

test('shared shell registry exports all custom-width lazy dialogs', () => {
  assert.match(shells, /InvestmentWatchlistLoadingShell/);
  assert.match(shells, /InvestmentProfileLoadingShell/);
  assert.match(watchlistShell, /investment-watchlist-dialog/);
  assert.match(shells, /export const botSkillsLoadingShell/);
  assert.match(shells, /export \{ default as globalSearchLoadingShell/);
  assert.match(shells, /export \{ default as settingsLoadingShell/);
});

test('watchlist and preferences entry points prefetch dialog chunks', () => {
  assert.match(investment, /onPointerEnter=\{\(\) => \{ void loadWatchlist\(\); \}\}/);
  assert.match(investment, /onPointerEnter=\{\(\) => \{ void loadPreferences\(\); \}\}/);
  assert.match(rail, /onPointerEnter=\{\(\) => \{ void loadGlobalSearchDialog\(\); \}\}/);
  assert.match(rail, /onPointerEnter=\{\(\) => \{ void loadSettingsDialog\(\); \}\}/);
});

test('LazyDialog suppresses wide fallback when a custom shell is provided', () => {
  assert.match(lazyDialog, /const shellWide = Fallback \? false : wide/);
});

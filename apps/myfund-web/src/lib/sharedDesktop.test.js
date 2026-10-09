import test from 'node:test';
import assert from 'node:assert/strict';
import { dictionaries } from './i18n.js';
import { readFileSync } from 'node:fs';

test('shared desktop additions preserve bilingual login, checkout and latest Web answer phases', () => {
  for (const language of ['zh', 'en']) for (const key of ['auth.or', 'auth.googleLogin', 'account.rechargeDesktopOpening',
    'account.rechargeDesktopFailed', 'skillpubs.intro.storeOpening', 'skillpubs.intro.storeFailed', 'chat.answerDrafting', 'chat.answerHumanizing']) {
    assert.ok(dictionaries[language][key], `${language}: ${key}`);
  }
  const chat = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
  assert.match(chat, /answerPhaseFromEvents/);
  const account = readFileSync(new URL('../pages/Account.jsx', import.meta.url), 'utf8');
  assert.match(account, /account\.overdueBalance/);
});

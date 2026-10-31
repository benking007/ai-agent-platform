import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { currentBotIdentity, resolveIcon } from './botIcon.js';
import { normalizeDelivery } from './thread.js';

test('a Bot identity follows current saved icon by ID, never another Bot with same name', () => {
  const saved = { id: 3, name: 'AIGF', icon: { shape: 'capsule', color: '#E11D48' } };
  const old = { id: '3', name: '旧名', icon: { shape: 'circle', color: '#E11D48' } };
  const shown = currentBotIdentity(old, [{ id: 4, name: 'AIGF' }, saved]);
  assert.equal(shown, saved);
  assert.deepEqual(resolveIcon(shown), resolveIcon(saved));
  assert.equal(currentBotIdentity(old, null), old);
  assert.equal(currentBotIdentity(null, [saved]), null);
  assert.equal(currentBotIdentity({ name: 'AIGF' }, [saved]).id, undefined);
});

test('legacy serialized peer icon is preserved instead of falling back to a different silhouette', () => {
  const delivery = normalizeDelivery({ direction: 'from', status: 'succeeded', agent: { kind: 'peer_bot', name: 'AIGF', bot: { id: 3, icon: '{"shape":"capsule","color":"#E11D48"}' } } });
  assert.deepEqual(delivery.agent.bot.icon, { shape: 'capsule', color: '#E11D48' });
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
  const rule = css.match(/\.delivery-pill \.delivery-face \.bot-face \{[^}]*\}/)?.[0];
  assert.doesNotMatch(rule, /width:|height:/);
  const launcher = css.match(/\.execution-launcher \.bot-face \{[^}]*\}/)?.[0];
  assert.doesNotMatch(launcher, /width:|height:/);
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(chat, /currentBotIdentity\(agent\.bot, bots\)/);
});

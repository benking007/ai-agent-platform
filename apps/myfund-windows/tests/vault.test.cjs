const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { SessionVault } = require('../electron/session-vault.cjs');
const crypto = {
  isEncryptionAvailable: () => true,
  encryptString: value => Buffer.from(value.split('').reverse().join('')),
  decryptString: buffer => buffer.toString().split('').reverse().join(''),
};
test('vault writes encrypted bytes, restores and logs out', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'myfund-vault-test-'));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const vault = new SessionVault(directory, crypto);
  await vault.load(); assert.equal(vault.token, null);
  await vault.save('not-in-browser');
  assert.ok(!(await fs.readFile(vault.file)).includes(Buffer.from('not-in-browser')));
  const restored = new SessionVault(directory, crypto);
  await restored.load(); assert.equal(restored.token, 'not-in-browser');
  await restored.clear(); assert.equal(restored.token, null);
  await assert.rejects(fs.access(restored.file));
});
test('missing encryption never falls back to plaintext', async () => {
  const vault = new SessionVault('/unused', { isEncryptionAvailable: () => false });
  assert.equal(vault.available(), false);
  await assert.rejects(vault.save('secret'), /安全存储/);
});
test('Linux basic_text fallback is rejected', () => {
  assert.equal(new SessionVault('/unused', { ...crypto, getSelectedStorageBackend: () => 'basic_text' }).available(), false);
});
test('logout queued behind an unfinished save cannot resurrect a session', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'myfund-vault-race-'));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const vault = new SessionVault(directory, crypto);
  await Promise.all([vault.save('one'), vault.save('two'), vault.clear()]);
  assert.equal(vault.token, null); await assert.rejects(fs.access(vault.file));
});

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { validateInstaller, sha256 } = require('../scripts/assemble-site-release.cjs');

test('public artifact validation rejects HTML, truncation and the wrong installer type', async t => {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'myfund-artifact-check-'));
  t.after(() => fs.rm(folder, { recursive: true })); // Own test-only mkdtemp directory.
  const file = path.join(folder, 'installer');
  await fs.writeFile(file, '<html>SPA fallback is not an installer</html>');
  await assert.rejects(validateInstaller(file, '.exe'), /small/);
  const bytes = Buffer.alloc(1024 * 1024);
  await fs.writeFile(file, bytes);
  await assert.rejects(validateInstaller(file, '.exe'), /Not an/);
  bytes.write('MZ');
  await fs.writeFile(file, bytes);
  assert.equal(await validateInstaller(file, '.exe'), bytes.length);
  await assert.rejects(validateInstaller(file, '.dmg'), /Not an/);
  bytes.write('koly', bytes.length - 512);
  await fs.writeFile(file, bytes);
  assert.equal(await validateInstaller(file, '.dmg'), bytes.length);
  assert.match(await sha256(file), /^[a-f0-9]{64}$/);
});

test('public packaging preserves signed release policy and protects existing website output', async () => {
  const root = path.resolve(__dirname, '..');
  const publicBuild = await fs.readFile(path.join(root, 'scripts/package-public.cjs'), 'utf8');
  const signedBuild = await fs.readFile(path.join(root, 'scripts/package-mac-release.cjs'), 'utf8');
  const siteBuild = await fs.readFile(path.join(root, 'scripts/assemble-site-release.cjs'), 'utf8');
  assert.match(publicBuild, /Official runtime checksum mismatch/);
  assert.match(publicBuild, /--universal/);
  assert.match(publicBuild, /--win', 'nsis'/);
  assert.match(signedBuild, /APPLE_ID/);
  assert.doesNotMatch(publicBuild, /spctl|xattr|DisableRealtimeMonitoring/);
  assert.match(siteBuild, /Preserving existing release/);
  assert.match(siteBuild, /Copy checksum mismatch/);
  assert.doesNotMatch(siteBuild, /cp\(root,/);
});

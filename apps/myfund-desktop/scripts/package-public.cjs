// Explicit unsigned distribution build requested by the owner. This is not the
// signed/notarized release script and never changes Gatekeeper or SmartScreen.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const manifest = require('../package.json');
const checksums = require('electron/checksums.json');
const cache = process.env.MYFUND_ELECTRON_CACHE;
const platforms = process.argv.slice(2);
if (!platforms.length || platforms.some(p => !['mac', 'windows'].includes(p))) throw new Error('Choose mac and/or windows explicitly');
if (!cache) throw new Error('MYFUND_ELECTRON_CACHE must contain verified Electron ZIPs');
const output = path.join(root, '.artifacts/public', manifest.version);
function run(args) {
  const result = spawnSync(process.execPath, args, { cwd: root, stdio: 'inherit' });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status || 1);
}
for (const platform of platforms) for (const arch of ['x64', 'arm64']) {
  const file = `electron-v${manifest.devDependencies.electron}-${platform === 'mac' ? 'darwin' : 'win32'}-${arch}.zip`;
  const bytes = fs.readFileSync(path.resolve(cache, file));
  if (crypto.createHash('sha256').update(bytes).digest('hex') !== checksums[file]) throw new Error(`Official runtime checksum mismatch: ${file}`);
}
const cli = require.resolve('electron-builder/cli.js');
for (const platform of platforms) {
  if (platform === 'mac') run([cli, '--mac', 'dmg', '--universal', `--config.directories.output=${output}`,
    `--config.electronDist=${path.resolve(cache)}`, '--config.mac.identity=null']);
  else for (const arch of ['x64', 'arm64']) run([cli, '--win', 'nsis', `--${arch}`, '--config.appId=work.myfund.windows',
    `--config.directories.output=${output}`, `--config.electronDist=${path.resolve(cache, `electron-v${manifest.devDependencies.electron}-win32-${arch}.zip`)}`]);
}
console.log(`Download packages are in ${output}. These packages are not distribution-signed or notarized.`);

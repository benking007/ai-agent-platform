const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');

const root = path.resolve(__dirname, '..');
const version = require('../package.json').devDependencies.electron;
const checksums = require('electron/checksums.json');
const [target = 'nsis', ...requested] = process.argv.slice(2);
if (!['zip', 'nsis'].includes(target)) throw new Error('Target must be zip or nsis');
const architectures = requested.length ? requested : ['x64', 'arm64'];
for (const arch of architectures) {
  if (!['x64', 'arm64'].includes(arch)) throw new Error('Architecture must be x64 or arm64');
  const filename = `electron-v${version}-win32-${arch}.zip`;
  const runtime = path.resolve(process.env.MYFUND_ELECTRON_CACHE || path.join(root, '.artifacts/runtime'), filename);
  // Retain the published Windows application identity for upgrades/uninstalls.
  const args = [require.resolve('electron-builder/cli.js'), '--win', target, `--${arch}`, '--config.appId=work.myfund.windows'];
  if (fs.existsSync(runtime)) {
    const hash = crypto.createHash('sha256').update(fs.readFileSync(runtime)).digest('hex');
    if (hash !== checksums[filename]) throw new Error(`Official runtime checksum mismatch: ${filename}`);
    args.push(`--config.electronDist=${runtime}`);
  }
  const result = spawnSync(process.execPath, args, { cwd: root, stdio: 'inherit' });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status || 1);
}

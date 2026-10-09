// Use macOS's native converter instead of downloading a separate icon tool.
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
if (process.platform !== 'darwin') throw new Error('Generate the macOS icon on a Mac.');
const root = path.resolve(__dirname, '..');
const tmp = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'myfund-icon-'));
const iconset = path.join(tmp, 'MyFund.iconset');
fs.mkdirSync(iconset);
function run(cmd, args) {
  const result = spawnSync(cmd, args, { stdio: 'pipe' });
  if (result.error || result.status !== 0) throw result.error || new Error(result.stderr.toString());
}
for (const size of [16, 32, 128, 256, 512]) {
  for (const scale of [1, 2]) run('/usr/bin/sips', ['-z', String(size * scale), String(size * scale), path.join(root, 'assets/icon.png'),
    '--out', path.join(iconset, `icon_${size}x${size}${scale === 2 ? '@2x' : ''}.png`)]);
}
run('/usr/bin/iconutil', ['-c', 'icns', iconset, '-o', path.join(root, 'assets/icon.icns')]);
// Only delete the generated mkdtemp directory after successful conversion.
fs.rmSync(tmp, { recursive: true });

const { spawnSync } = require('node:child_process');

// Verification .app builds may be unsigned; public releases may not silently be.
if (!process.env.CSC_LINK || !process.env.CSC_NAME || !process.env.APPLE_ID || !process.env.APPLE_APP_SPECIFIC_PASSWORD || !process.env.APPLE_TEAM_ID) {
  throw new Error('Public macOS releases require Developer ID signing and Apple notarization credentials. Use package:mac:arm64/x64 only for verification builds.');
}
const args = [require.resolve('electron-builder/cli.js'), '--mac', 'dmg', '--arm64', '--x64',
  `--config.mac.identity=${process.env.CSC_NAME}`, '--config.mac.notarize=true', '--config.mac.hardenedRuntime=true', '--config.forceCodeSigning=true'];
const result = spawnSync(process.execPath, args, { cwd: require('node:path').resolve(__dirname, '..'), stdio: 'inherit' });
if (result.error) throw result.error;
process.exit(result.status || 0);

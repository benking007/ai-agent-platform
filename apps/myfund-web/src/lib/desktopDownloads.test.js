import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DESKTOP_DOWNLOADS, DESKTOP_VERSION, deviceFromHints, detectDesktopDevice, recommendedDownload } from './desktopDownloads.js';
import { dictionaries } from './i18n.js';

test('Chromium OS architecture hints choose Windows ARM64 / x64 without guessing from browser branding', async () => {
  for (const [architecture, bitness, id] of [['arm', '64', 'windows-arm64'], ['x86', '64', 'windows-x64'], ['x86', '32', null]]) {
    const device = await detectDesktopDevice({ userAgent: 'Windows NT 10.0; Win64; x64', platform: 'Win32', userAgentData: {
      platform: 'Windows', getHighEntropyValues: async keys => {
        assert.ok(keys.includes('architecture')); return { platform: 'Windows', architecture, bitness };
      },
    } });
    assert.equal(device.os, 'windows'); assert.equal(recommendedDownload(device), id);
  }
  assert.equal(recommendedDownload(deviceFromHints({ platform: 'Win32', hints: { architecture: 'x86', bitness: '32', wow64: true } })), 'windows-x64');
});
test('Apple Silicon disguised as Intel still gets the correct universal Mac package', () => {
  for (const architecture of ['arm', 'x86', undefined]) {
    const device = deviceFromHints({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', platform: 'MacIntel', hints: { architecture, bitness: '64' } });
    assert.equal(recommendedDownload(device), 'mac');
    if (!architecture) assert.equal(device.arch, null);
  }
});
test('privacy denial and emulated Windows browser never fabricate architecture', async () => {
  const device = await detectDesktopDevice({ platform: 'Win32', userAgent: 'Windows NT 10.0; Win64; x64', userAgentData: {
    platform: 'Windows', getHighEntropyValues: async () => { throw new Error('Denied'); },
  } });
  assert.deepEqual(device, { os: 'windows', arch: null }); assert.equal(recommendedDownload(device), null);
});
test('iPad desktop mode, phones and Linux do not claim to match an installer', () => {
  for (const details of [{ platform: 'MacIntel', maxTouchPoints: 5 }, { userAgent: 'iPad Macintosh' },
    { userAgent: 'Android' }, { hints: { mobile: true, platform: 'Windows' } }, { platform: 'Linux x86_64' }]) {
    assert.equal(recommendedDownload(deviceFromHints(details)), null);
  }
});
test('catalog is immutable, versioned, matches app version and every label is bilingual', () => {
  const manifest = JSON.parse(readFileSync(new URL('../../../myfund-desktop/package.json', import.meta.url)));
  assert.equal(DESKTOP_VERSION, manifest.version); assert.ok(Object.isFrozen(DESKTOP_DOWNLOADS));
  for (const item of DESKTOP_DOWNLOADS) {
    assert.equal(item.href, `/downloads/myfund/${manifest.version}/${item.file}`);
    for (const language of ['zh', 'en']) assert.ok(dictionaries[language][item.labelKey]);
  }
  const component = readFileSync(new URL('../components/DesktopDownload.jsx', import.meta.url), 'utf8');
  assert.match(component, /myfundDesktop/); assert.match(component, /aria-expanded/); assert.match(component, /ArrowDown/);
  assert.match(component, /pointerdown/); assert.match(component, /focusin/); assert.match(component, /Escape/);
  assert.doesNotMatch(component, /测试版|未签名|beta|unsigned/);
  const page = readFileSync(new URL('../pages/NewTask.jsx', import.meta.url), 'utf8');
  assert.match(page, /!inConversation && <DesktopDownload/);
});

test('public home reuses downloads outside authentication with responsive header placement', () => {
  const page = readFileSync(new URL('../pages/Landing.jsx', import.meta.url), 'utf8');
  const component = readFileSync(new URL('../components/DesktopDownload.jsx', import.meta.url), 'utf8');
  const css = readFileSync(new URL('../styles/landing.css', import.meta.url), 'utf8');
  assert.match(page, /import DesktopDownload from '\.\.\/components\/DesktopDownload\.jsx'/);
  assert.match(page, /className="landing-top-actions">\s*<DesktopDownload placement="inline" \/>/);
  assert.doesNotMatch(page, /getToken\(|api\.(get|post)\(/);
  assert.match(component, /placement = 'toolbar'/);
  assert.match(component, /placement === 'inline' \? 'desktop-download-inline'/);
  assert.match(css, /\.landing-top-actions\s*\{[^}]*flex-wrap: wrap;[^}]*margin-left: auto;/s);
  assert.match(css, /\.landing-top-actions\s*\{[^}]*position: relative;/s);
  assert.match(css, /\.landing \.desktop-download\s*\{ position: static; \}/);
  assert.match(css, /\.landing \.desktop-download-panel\s*\{[^}]*100vw - 32px[^}]*100dvh - 140px/s);
});

// Versioned URLs remain immutable: deploy the download files before the Web UI.
export const DESKTOP_VERSION = '0.2.1';
const base = `/downloads/myfund/${DESKTOP_VERSION}`;
export const DESKTOP_DOWNLOADS = Object.freeze([
  { id: 'mac', os: 'mac', arch: 'universal', file: `MyFund-${DESKTOP_VERSION}-universal.dmg`, href: `${base}/MyFund-${DESKTOP_VERSION}-universal.dmg`, labelKey: 'download.mac' },
  { id: 'windows-x64', os: 'windows', arch: 'x64', file: `MyFund-${DESKTOP_VERSION}-x64-setup.exe`, href: `${base}/MyFund-${DESKTOP_VERSION}-x64-setup.exe`, labelKey: 'download.windowsX64' },
  { id: 'windows-arm64', os: 'windows', arch: 'arm64', file: `MyFund-${DESKTOP_VERSION}-arm64-setup.exe`, href: `${base}/MyFund-${DESKTOP_VERSION}-arm64-setup.exe`, labelKey: 'download.windowsArm' },
]);

export function deviceFromHints({ userAgent = '', platform = '', maxTouchPoints = 0, hints = {} } = {}) {
  // Desktop-mode iPad Safari reports MacIntel; it is not a Mac installer target.
  if (hints.mobile || /Android|iPhone|iPad|Windows Phone/i.test(userAgent) || (/Mac/i.test(platform) && maxTouchPoints > 1)) return { os: null, arch: null };
  const reportedPlatform = hints.platform || platform;
  const os = /Windows|Win32|Win64/i.test(reportedPlatform) || /Windows NT/i.test(userAgent) ? 'windows'
    : /macOS|Mac/i.test(reportedPlatform) || /Macintosh/i.test(userAgent) ? 'mac' : null;
  let arch = null;
  if (/^(arm|aarch64)$/i.test(hints.architecture || '') && hints.bitness !== '32') arch = 'arm64';
  else if (/^(x86|x64)$/i.test(hints.architecture || '') && (hints.bitness === '64' || hints.wow64)) arch = 'x64';
  else if (/\bARM64\b|\baarch64\b/i.test(userAgent)) arch = 'arm64';
  // MacIntel and "Intel Mac OS X" are spoofed even on Apple Silicon. Do not infer
  // architecture from them, or from Win64/x64 (which can be an emulated browser).
  return { os, arch };
}

export async function detectDesktopDevice(nav = globalThis.navigator) {
  const basics = { userAgent: nav?.userAgent, platform: nav?.platform, maxTouchPoints: nav?.maxTouchPoints };
  let hints = nav?.userAgentData || {};
  try {
    if (nav?.userAgentData?.getHighEntropyValues) hints = { platform: hints.platform, mobile: hints.mobile,
      ...await nav.userAgentData.getHighEntropyValues(['platform', 'architecture', 'bitness', 'wow64']) };
  } catch { /* Privacy policy may deny architecture; retain OS-only detection. */ }
  return deviceFromHints({ ...basics, hints });
}

export function recommendedDownload(device) {
  return DESKTOP_DOWNLOADS.find(item => item.os === device?.os && (item.arch === 'universal' || item.arch === device?.arch))?.id || null;
}

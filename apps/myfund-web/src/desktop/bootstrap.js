export async function initializeDesktop() {
  const bridge = window.myfundDesktop;
  // Native preview fixtures must be just as side-effect-free as browser samples.
  if (import.meta.env.DEV && window.location.pathname === '/desktop-qa') window.myfundLocalQA = true;
  if (!bridge) {
    if (import.meta.env.DEV && window.location.pathname === '/desktop-qa') {
      document.documentElement.dataset.desktop = 'qa';
      window.myfundLocalQA = true;
    }
    return;
  }
  document.documentElement.dataset.desktop = bridge.platform;
  // Old browser JWTs are never imported into the desktop session.
  localStorage.removeItem('myfund_token');
  const { signedIn, secureStorage } = await bridge.session();
  window.myfundDesktopSession = signedIn;
  window.myfundSecureStorage = secureStorage;
  if (signedIn) localStorage.setItem('myfund_token', 'desktop-session');
}

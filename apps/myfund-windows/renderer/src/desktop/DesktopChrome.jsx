import { useEffect } from 'react';

export default function DesktopChrome() {
  useEffect(() => {
    if (!window.myfundDesktop) return undefined;
    const update = () => window.myfundDesktop.windowAppearance(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light').catch(() => {});
    const observer = new MutationObserver(update);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    update();
    return () => observer.disconnect();
  }, []);
  if (!window.myfundDesktop && document.documentElement.dataset.desktop !== 'qa') return null;
  return <header className="desktop-titlebar" aria-label="MyFund 窗口">
    <span className="desktop-titlebar-brand">myfund<span>.work</span></span>
    {window.myfundDesktop && !window.myfundSecureStorage && <span className="desktop-storage-warning" role="alert">系统安全存储不可用，暂时无法登录</span>}
  </header>;
}

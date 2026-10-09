import { useEffect, useId, useRef, useState } from 'react';
import { useTranslation } from '../lib/i18n.js';
import { DESKTOP_DOWNLOADS, DESKTOP_VERSION, detectDesktopDevice, recommendedDownload } from '../lib/desktopDownloads.js';
import '../styles/desktop-download.css';

function DownloadIcon() {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}
function PlatformIcon({ os }) {
  return os === 'mac'
    ? <svg width="24" height="24" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M15.1 5.1c1-1.1 1.5-2.4 1.4-3.7-1.4.1-2.9.8-3.8 1.8-.8.9-1.4 2.2-1.3 3.5 1.4.1 2.7-.6 3.7-1.6ZM19.8 13c0-2 1.6-3 1.7-3.1-1-1.4-2.4-1.6-3-1.7-1.3-.2-2.7.8-3.4.8-.8 0-1.9-.8-3-.8-1.6 0-3 .9-3.8 2.2-1.6 2.7-.4 6.7 1.1 8.9.8 1.1 1.7 2.2 2.8 2.1 1.1 0 1.6-.7 3-.7s1.9.7 3.1.7c1.2 0 2-.9 2.7-2.1.9-1.3 1.3-2.6 1.3-2.7-.1 0-2.5-.9-2.5-3.6Z" /></svg>
    : <svg width="24" height="24" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="m2 4 9-1.3V11H2zm11-1.6L22 1v10h-9zM2 13h9v8.3L2 20zm11 0h9v10l-9-1.4z" /></svg>;
}

export default function DesktopDownload({ placement = 'toolbar' }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [device, setDevice] = useState({ os: null, arch: null });
  const root = useRef(null);
  const trigger = useRef(null);
  const panel = useRef(null);
  const focusOnOpen = useRef(false);
  const id = useId();
  const recommended = recommendedDownload(device);
  const isDesktop = typeof window !== 'undefined' && Boolean(window.myfundDesktop);

  useEffect(() => {
    if (isDesktop) return undefined;
    let mounted = true;
    detectDesktopDevice().then(value => { if (mounted) setDevice(value); });
    return () => { mounted = false; };
  }, [isDesktop]);
  useEffect(() => {
    if (!open) return undefined;
    if (focusOnOpen.current) { panel.current?.querySelector('a')?.focus(); focusOnOpen.current = false; }
    const outside = event => { if (!root.current?.contains(event.target)) setOpen(false); };
    const escape = event => {
      if (event.key === 'Escape') { event.preventDefault(); setOpen(false); trigger.current?.focus(); }
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('focusin', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('focusin', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);
  if (isDesktop) return null;

  return <div className={placement === 'inline' ? 'desktop-download-inline' : 'desktop-download-toolbar'}>
    <div className="desktop-download" ref={root}>
      <button className="desktop-download-trigger" type="button" ref={trigger} aria-expanded={open} aria-controls={id}
        onClick={() => setOpen(value => !value)} onKeyDown={event => {
          if (event.key === 'ArrowDown') { event.preventDefault(); focusOnOpen.current = true; setOpen(true); }
        }}><span>{t('download.button')}</span><DownloadIcon /></button>
      {open && <section className="desktop-download-panel" id={id} ref={panel} aria-label={t('download.title')}>
        <div className="desktop-download-heading"><span>{t('download.title')}</span><span>v{DESKTOP_VERSION}</span></div>
        <div className="desktop-download-options">
          {DESKTOP_DOWNLOADS.map(item => <a className="desktop-download-option" href={item.href} download={item.file} key={item.id}
            onClick={() => setOpen(false)} data-recommended={recommended === item.id || undefined}>
            <PlatformIcon os={item.os} />
            <span className="desktop-download-label"><span>{t(item.labelKey)}</span><small>{t(item.os === 'mac' ? 'download.macHint' : 'download.windowsHint')}</small></span>
            {recommended === item.id && <span className="desktop-download-badge">{t('download.current')}</span>}
            <span className="desktop-download-arrow" aria-hidden="true">›</span>
          </a>)}
        </div>
        {device.os === 'windows' && !recommended && <p className="desktop-download-help">{t('download.chooseArchitecture')}</p>}
      </section>}
    </div>
  </div>;
}

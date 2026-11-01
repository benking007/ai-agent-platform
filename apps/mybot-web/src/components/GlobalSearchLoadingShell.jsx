import { useLayoutEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { handleDialogKey, isDialogBackdrop } from '../lib/dialogFocus.js';
import { searchText } from '../lib/globalSearch.js';
import { useTranslation } from './PreferencesProvider.jsx';
import './globalSearch.css';

/** Lazy-load placeholder that matches GlobalSearchDialog layout so width does not jump. */
export default function GlobalSearchLoadingShell({ title, onClose }) {
  const { language } = useTranslation();
  const copy = searchText(language);
  const panelRef = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useLayoutEffect(() => {
    const previous = document.activeElement;
    const trigger = document.querySelector('[data-rail="search"]');
    const root = document.getElementById('root');
    const previousInert = root?.inert;
    const previousOverflow = document.body.style.overflow;
    if (root) root.inert = true;
    document.body.style.overflow = 'hidden';
    panelRef.current?.focus({ preventScroll: true });
    const keydown = (event) => {
      if (event.defaultPrevented || document.querySelector('[data-feature-overlay]:not([inert])')) return;
      if (handleDialogKey(event, panelRef.current, () => closeRef.current?.())) return;
    };
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('keydown', keydown);
      if (root) root.inert = previousInert;
      document.body.style.overflow = previousOverflow;
      if (trigger?.isConnected) trigger.focus({ preventScroll: true });
      else if (previous?.isConnected && !previous.closest('[inert]')) previous.focus({ preventScroll: true });
    };
  }, []);

  return createPortal(
    <div className="global-search-shade" onPointerDown={(event) => { if (isDialogBackdrop(event)) closeRef.current?.(); }}>
      <section
        ref={panelRef}
        className="global-search-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title || copy.title}
        tabIndex={-1}
      >
        <h2 className="sr-only">{title || copy.title}</h2>
        <div className="global-search-input-row" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></svg>
          <span className="global-search-loading-input" />
          <span className="wl-close-circle" aria-hidden="true">×</span>
        </div>
        <p className="global-search-notice" role="status">{copy.loading}</p>
      </section>
    </div>,
    document.body,
  );
}

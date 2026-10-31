import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from './PreferencesProvider.jsx';
import ErrorNotice from './ErrorNotice.jsx';
import { botPageSharesApi, botPageShareUrl } from '../lib/botPageShares.js';
import { botPageShareText } from '../lib/botPageShareStrings.js';
import { copyTextToClipboard } from '../lib/shareLogic.js';
import '../styles/bot-page-shares.css';

function OpenPageShareDialog({ botId, libraryItemId, title, onClose }) {
  const { language } = useTranslation();
  const text = (key) => botPageShareText(language, key);
  const [share, setShare] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [copyState, setCopyState] = useState('');
  const dialogRef = useRef(null);
  const cancelRef = useRef(null);
  const inputRef = useRef(null);
  const locked = useRef(false);
  const mounted = useRef(false);
  const copiedTimer = useRef(null);
  const url = botPageShareUrl(share);

  useEffect(() => {
    if (!busy) cancelRef.current?.focus({ preventScroll: true });
  }, [busy, share]);

  useEffect(() => {
    mounted.current = true;
    const trigger = document.activeElement;
    const previousOverflow = document.body.style.overflow;
    const backgrounds = [...document.querySelectorAll('.app-shell, .reader-shade')]
      .map((element) => ({ element, inert: element.inert }));
    backgrounds.forEach(({ element }) => { element.inert = true; });
    document.body.style.overflow = 'hidden';
    cancelRef.current?.focus({ preventScroll: true });
    const onKey = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation();
        if (!locked.current) onClose();
      }
      if (event.key !== 'Tab') return;
      const controls = [...dialogRef.current.querySelectorAll('button:not(:disabled), input:not(:disabled), a[href], summary')]
        .filter((element) => element.getClientRects().length);
      const first = controls[0]; const last = controls[controls.length - 1];
      if (!first) { event.preventDefault(); return; }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === dialogRef.current)) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || document.activeElement === dialogRef.current)) {
        event.preventDefault(); first.focus();
      }
    };
    document.addEventListener('keydown', onKey, true);
    return () => {
      mounted.current = false;
      window.clearTimeout(copiedTimer.current);
      document.removeEventListener('keydown', onKey, true);
      backgrounds.forEach(({ element, inert }) => { element.inert = inert; });
      document.body.style.overflow = previousOverflow;
      if (trigger?.isConnected) trigger.focus({ preventScroll: true });
    };
  }, []);

  async function createShare() {
    if (locked.current || share) return;
    locked.current = true; setBusy(true); setError(null);
    dialogRef.current?.focus({ preventScroll: true });
    try {
      const result = await botPageSharesApi.create(botId, libraryItemId);
      if (!mounted.current) return;
      setShare(result);
    } catch (err) {
      if (mounted.current) setError(err);
    } finally {
      locked.current = false;
      if (mounted.current) { setBusy(false); cancelRef.current?.focus({ preventScroll: true }); }
    }
  }

  async function copyLink() {
    if (!url || copyState === 'copying') return;
    window.clearTimeout(copiedTimer.current);
    setCopyState('copying');
    const copied = await copyTextToClipboard(url);
    if (!mounted.current) return;
    setCopyState(copied ? 'copied' : 'manualCopy');
    if (!copied) { inputRef.current?.focus(); inputRef.current?.select(); }
    else copiedTimer.current = window.setTimeout(() => setCopyState(''), 3000);
  }

  return createPortal(
    <div className="bot-page-share-overlay" onClick={(event) => { if (event.target === event.currentTarget && !locked.current) onClose(); }}>
      <section className="bot-page-share-dialog" role="dialog" aria-modal="true" aria-labelledby="bot-page-share-title" aria-describedby="bot-page-share-exposure" aria-busy={busy} tabIndex={-1} ref={dialogRef} data-testid="bot-page-share-dialog">
        <header className="bot-page-share-header"><h2 id="bot-page-share-title">{text(share ? 'created' : 'title')}</h2><button type="button" className="wl-close-circle" onClick={onClose} disabled={busy} aria-label={text('close')}>×</button></header>
        <div className="bot-page-share-document"><span>{text('page')}</span><strong>{title || text('untitled')}</strong></div>
        <p id="bot-page-share-exposure" className="bot-page-share-exposure">{text(share ? 'ready' : 'exposure')}</p>
        <p className="bot-page-share-note">{text('scope')}</p>
        <p className="bot-page-share-note">{text('manage')}</p>
        {error ? <ErrorNotice error={error} onRetry={createShare} pending={busy} /> : null}
        {share && !url ? <p className="bot-page-share-copy-status" role="alert">{text('invalidLink')}</p> : null}
        {url ? <div className="bot-page-share-link"><label htmlFor="bot-page-share-url">{text('link')}</label><input id="bot-page-share-url" ref={inputRef} value={url} readOnly onFocus={(event) => event.target.select()} /><p className="bot-page-share-copy-status" role="status" aria-live="polite">{copyState ? text(copyState) : '\u00a0'}</p></div> : null}
        <footer className="bot-page-share-actions">
          <button type="button" className="btn-secondary" ref={cancelRef} onClick={onClose} disabled={busy}>{text(share ? 'close' : 'cancel')}</button>
          {!share ? <button type="button" className="btn-primary" onClick={createShare} disabled={busy}>{text(busy ? 'creating' : 'confirm')}</button> : null}
          {url ? <><a className="btn-secondary" href={url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{text('open')}</a><button type="button" className="btn-primary" onClick={copyLink} disabled={copyState === 'copying'}>{text(copyState === 'copying' ? 'copying' : copyState === 'copied' ? 'copied' : 'copy')}</button></> : null}
        </footer>
      </section>
    </div>, document.body,
  );
}

export default function BotPageShareDialog({ open, ...props }) {
  return open ? <OpenPageShareDialog key={`${props.botId}:${props.libraryItemId}`} {...props} /> : null;
}

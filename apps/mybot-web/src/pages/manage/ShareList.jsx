import { useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import FeatureDialog from '../../features/automations/components/FeatureDialog.jsx';
import { botPageSharesApi, botPageShareUrl } from '../../lib/botPageShares.js';
import { botSharePageText, formatBotShareDate } from '../../lib/botSharePageStrings.js';
import { copyTextToClipboard } from '../../lib/shareLogic.js';
import ManageScaffold from './ManageScaffold.jsx';
import '../../styles/bot-page-shares.css';

export default function ShareList() {
  const { id: botId } = useParams();
  const { language } = useTranslation();
  const text = (key) => botSharePageText(language, key);
  const [view, setView] = useState({ botId, phase: 'loading', items: [], error: '' });
  const [attempt, setAttempt] = useState(0);
  const [confirmation, setConfirmation] = useState(null);
  const [pending, setPending] = useState(null);
  const [actionError, setActionError] = useState('');
  const [notice, setNotice] = useState('');
  const [manualUrl, setManualUrl] = useState('');
  const generation = useRef(0);
  const actionLock = useRef(null);
  const focusTarget = useRef(null);
  const current = view.botId === botId ? view : { phase: 'loading', items: [], error: '' };

  useEffect(() => {
    const gen = ++generation.current;
    const controller = new AbortController();
    actionLock.current = null;
    setPending(null);
    setConfirmation(null);
    setActionError('');
    setNotice('');
    setManualUrl('');
    setView({ botId, phase: 'loading', items: [], error: '' });
    botPageSharesApi.list(botId, { signal: controller.signal }).then((data) => {
      if (controller.signal.aborted || generation.current !== gen) return;
      setView({ botId, phase: 'ready', items: Array.isArray(data?.items) ? data.items : [], error: '' });
    }).catch((error) => {
      if (!controller.signal.aborted && generation.current === gen) {
        setView({ botId, phase: 'error', items: [], error });
      }
    });
    return () => { controller.abort(); generation.current += 1; };
  }, [botId, attempt]);

  useEffect(() => {
    if (!notice) return undefined;
    const timer = window.setTimeout(() => setNotice(''), 4000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  function requestConfirmation(kind, item) {
    if (actionLock.current) return;
    setActionError('');
    setConfirmation({ botId, kind, item });
  }

  async function copy(item) {
    const url = botPageShareUrl(item);
    if (!url || actionLock.current) return;
    const gen = generation.current;
    setActionError('');
    setManualUrl('');
    try {
      const copied = await copyTextToClipboard(url);
      if (generation.current !== gen) return;
      if (!copied) {
        setManualUrl(url);
        setActionError('copyFailed');
      } else setNotice('copied');
    } catch {
      if (generation.current === gen) { setManualUrl(url); setActionError('copyFailed'); }
    }
  }

  async function confirmAction() {
    const target = confirmation;
    if (!target || target.botId !== botId || actionLock.current) return;
    const gen = generation.current;
    const lock = {};
    actionLock.current = lock;
    setPending(target.item.id);
    setActionError('');
    try {
      if (target.kind === 'stop') await botPageSharesApi.revoke(botId, target.item.id);
      else await botPageSharesApi.delete(botId, target.item.id);
      if (generation.current !== gen || actionLock.current !== lock) return;
      setView((previous) => previous.botId !== botId ? previous : {
        ...previous,
        items: target.kind === 'stop'
          ? previous.items.map((item) => item.id === target.item.id ? { ...item, status: 'revoked' } : item)
          : previous.items.filter((item) => item.id !== target.item.id),
      });
      setConfirmation(null);
      setManualUrl('');
      setNotice(target.kind === 'stop' ? 'stopped' : 'deleted');
      // The action button may disappear after revocation/deletion. Keep
      // keyboard users on a stable list landmark when the modal closes.
      window.requestAnimationFrame(() => {
        if (generation.current === gen) focusTarget.current?.focus({ preventScroll: true });
      });
    } catch {
      if (generation.current === gen && actionLock.current === lock) setActionError('actionFailed');
    } finally {
      if (generation.current === gen && actionLock.current === lock) {
        actionLock.current = null;
        setPending(null);
      }
    }
  }

  const activeConfirmation = confirmation?.botId === botId ? confirmation : null;
  return <ManageScaffold title={text('title')} backTo={`/${botId}/manage`}>
    <section className="bot-page-shares" aria-label={text('title')} aria-busy={current.phase === 'loading'}>
      <div className="bot-share-list-toolbar">
        <p className="manage-muted" tabIndex={-1} ref={focusTarget}>{text('intro')}</p>
        <button type="button" disabled={current.phase === 'loading' || pending != null} onClick={() => setAttempt((value) => value + 1)}>{text('refresh')}</button>
      </div>
      {notice ? <p className="bot-share-notice" role="status">{text(notice)}</p> : null}
      {current.phase === 'loading' ? <p className="manage-muted" role="status">{text('loading')}</p> : null}
      {current.phase === 'error' ? <div className="bot-share-error" role="alert"><p>{text('loadFailed')}</p><button type="button" onClick={() => setAttempt((value) => value + 1)}>{text('retry')}</button></div> : null}
      {actionError && !activeConfirmation ? <p className="bot-share-error" role="alert">{text(actionError)}</p> : null}
      {manualUrl ? <input className="bot-share-manual-url" value={manualUrl} readOnly aria-label={text('copy')} onFocus={(event) => event.currentTarget.select()} /> : null}
      {current.phase === 'ready' && current.items.length === 0 ? <div className="manage-placeholder"><p>{text('empty')}</p><p className="manage-muted">{text('emptyHint')}</p></div> : null}
      <ul className="bot-share-list">
        {current.items.map((item) => {
          const active = item.status === 'active';
          const url = active ? botPageShareUrl(item) : '';
          const title = String(item.title || text('untitled'));
          const date = formatBotShareDate(item.created_at, language);
          return <li key={item.id} className="bot-share-row">
            <div className="bot-share-row-copy"><h2>{title}</h2><div className="bot-share-row-meta"><span className={`bot-share-status${active ? ' is-active' : ''}`}>{text(active ? 'active' : 'revoked')}</span><span>{text('created')} {date ? <time dateTime={item.created_at}>{date}</time> : text('unknownDate')}</span></div></div>
            <div className="bot-share-row-actions">
              {url ? <><button type="button" disabled={pending != null} onClick={() => void copy(item)} aria-label={`${text('copy')} · ${title}`}>{text('copy')}</button><a href={url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" aria-label={`${text('open')} · ${title}`}>{text('open')}</a></> : null}
              {active ? <button type="button" disabled={pending != null} onClick={() => requestConfirmation('stop', item)} aria-label={`${text('stop')} · ${title}`}>{text('stop')}</button> : null}
              <button type="button" className="bot-share-danger" disabled={pending != null} onClick={() => requestConfirmation('delete', item)} aria-label={`${text('remove')} · ${title}`}>{text('remove')}</button>
            </div>
          </li>;
        })}
      </ul>
    </section>
    {activeConfirmation ? <FeatureDialog title={text(activeConfirmation.kind === 'stop' ? 'stopTitle' : 'deleteTitle')} busy={pending != null} onClose={() => { if (!actionLock.current) { setConfirmation(null); setActionError(''); } }} className="bot-share-confirm" actions={<><button type="button" className="btn-ghost" disabled={pending != null} onClick={() => { setConfirmation(null); setActionError(''); }}>{text('cancel')}</button><button type="button" className="btn-primary" disabled={pending != null} onClick={() => void confirmAction()}>{text(pending != null ? 'working' : activeConfirmation.kind === 'stop' ? 'confirmStop' : 'confirmDelete')}</button></>}>
      <p className="bot-share-confirm-title">{activeConfirmation.item.title || text('untitled')}</p>
      <p>{text(activeConfirmation.kind === 'stop' ? 'stopHint' : 'deleteHint')}</p>
      {actionError ? <p className="bot-share-error" role="alert">{text(actionError)}</p> : null}
    </FeatureDialog> : null}
  </ManageScaffold>;
}

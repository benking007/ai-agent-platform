import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import { microAppsApi, microPreviewVersion, microShareUrl } from '../../lib/microAppsApi.js';
import { MICRO_ACTIVE_PHASES, microAppViewFromDetail } from '../../lib/thread.js';
import MicroIcon from './MicroIcon.jsx';
import { microCopy } from './copy.js';
import './microAppCard.css';

const MicroAppPreview = lazy(() => import('./MicroAppPreview.jsx'));
const POLL_MS = 5000;

/** A micro app attached to a bot reply: live state, inline preview, open, share. */
export default function MicroAppCard({ card, onOpen, disabled = false }) {
  const { language } = useTranslation();
  const copy = microCopy(language);
  const text = copy.chatCard;
  const { intent } = card;
  const [app, setApp] = useState(card.app);
  const [previewing, setPreviewing] = useState(false);
  const [copiedUrl, setCopiedUrl] = useState('');
  const [sharePath, setSharePath] = useState(card.app?.share_path || '');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const appId = app?.app_id || '';
  const active = MICRO_ACTIVE_PHASES.has(app?.phase || '');

  useEffect(() => { setApp(card.app); }, [card.app]);

  useEffect(() => {
    if (!appId || !active) return undefined;
    let cancelled = false;
    const timer = setInterval(async () => {
      try {
        const next = microAppViewFromDetail(await microAppsApi.get(appId));
        if (!cancelled && next) {
          setApp(next);
          if (next.share_path) setSharePath(next.share_path);
        }
      } catch { /* keep the last known state; the next poll retries */ }
    }, POLL_MS);
    return () => { cancelled = true; clearInterval(timer); };
  }, [appId, active]);

  const previewVersion = microPreviewVersion(app);
  const published = Number(app?.published_version || 0) > 0;
  const title = app?.title || (intent === 'create' ? text.createTitle : copy.title);

  async function share() {
    if (lock.current || !app || !published) return;
    lock.current = true; setBusy(true); setError(null);
    try {
      let path = sharePath;
      if (!path) {
        const result = await microAppsApi.share(app.app_id);
        path = result?.share_path || '';
        setSharePath(path);
      }
      const url = microShareUrl({ share_path: path });
      if (!url) throw new Error(text.shareNeedsPublish);
      await navigator.clipboard.writeText(url);
      setCopiedUrl(url);
    } catch (failure) { setError(failure); }
    finally { lock.current = false; setBusy(false); }
  }

  if (card.deleted) {
    return <article className="micro-chat-card is-muted"><header><MicroIcon size={18} /><span>{text.deleted}</span></header></article>;
  }
  const phase = app?.phase ? text.phases[app.phase] || '' : '';
  const kicker = intent === 'create' ? text.createTitle : intent === 'edit' ? text.editTitle : text.label;
  const phaseNote = intent !== 'show' && app ? text.phaseNotes[app.phase] || '' : '';
  return <article className={`micro-chat-card micro-chat-card--${intent}`} aria-label={`${text.label}: ${title}`}>
    <header>
      <span className="micro-chat-card-mark"><MicroIcon size={18} /></span>
      <div className="micro-chat-card-heading">
        <span className="micro-chat-card-kicker">{kicker}</span>
        <strong>{title}</strong>
      </div>
      {phase ? <span className={`micro-chat-card-phase is-${app.phase}`}>{phase}{previewVersion ? ` · ${text.version.replace('{version}', String(previewVersion))}` : ''}</span> : null}
    </header>
    {intent === 'show' && app?.summary ? <p className="micro-chat-card-body">{app.summary}</p> : null}
    {intent !== 'show' ? <p className="micro-chat-card-body micro-chat-card-prompt">{card.prompt}</p> : null}
    {intent !== 'show' && !app ? <p className="micro-chat-card-note">{text.proposalNote}</p> : null}
    {phaseNote ? <p className="micro-chat-card-note micro-chat-card-status" role="status">
      {active ? <span className="micro-spinner" aria-hidden="true" /> : null}{phaseNote}
    </p> : null}
    {previewing && app ? <div className="micro-chat-card-preview">
      {previewVersion ? <Suspense fallback={<div className="micro-chat-card-loading" role="status"><span className="micro-spinner" />{copy.running}</div>}>
        <MicroAppPreview appId={app.app_id} version={previewVersion} copy={copy} />
      </Suspense> : <p className="micro-chat-card-note">{text.previewUnavailable}</p>}
    </div> : null}
    {error ? <ErrorNotice error={error} onDismiss={() => setError(null)} /> : null}
    <footer>
      {intent === 'create' && !app ? <button type="button" className="micro-button primary" disabled={disabled} onClick={() => onOpen({ mode: 'create', prompt: card.prompt })}>{text.start}</button> : null}
      {app ? <>
        {previewVersion ? <button type="button" className="micro-button" aria-expanded={previewing} onClick={() => setPreviewing((value) => !value)}>
          <MicroIcon name="play" size={14} />{previewing ? text.hidePreview : text.preview}
        </button> : null}
        <button type="button" className="micro-button" onClick={() => onOpen({ mode: 'open', appId: app.app_id })}>{text.open}</button>
        <button type="button" className="micro-button" disabled={!published || busy} title={published ? undefined : text.shareNeedsPublish} onClick={share}>
          <MicroIcon name="share" size={15} />{copiedUrl ? text.shareCopied : published ? text.share : text.shareNeedsPublish}
        </button>
      </> : null}
    </footer>
  </article>;
}

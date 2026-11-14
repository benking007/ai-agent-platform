import { useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { microShareUrl } from '../../lib/microAppsApi.js';
import { installPublicShareRobots } from '../../lib/publicSharePresentation.js';
import { MicroRuntime } from './MicroResearch.jsx';
import MicroIcon from './MicroIcon.jsx';
import { microCopy } from './copy.js';

export default function PublicMicroShare() {
  const { token } = useParams();
  const { language } = useTranslation();
  const copy = microCopy(language);
  const text = copy.publicPage;
  const stage = useRef(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [copied, setCopied] = useState(false);
  const url = microShareUrl({ share_path: `/micro-share/${token}` });
  const canFullscreen = typeof document !== 'undefined' && Boolean(document.fullscreenEnabled);
  useEffect(() => installPublicShareRobots(document), []);
  useEffect(() => {
    const previous = document.title;
    document.title = `${copy.title} · InvstBot`;
    return () => { document.title = previous; };
  }, [copy.title]);
  useEffect(() => {
    const sync = () => setFullscreen(document.fullscreenElement === stage.current);
    document.addEventListener('fullscreenchange', sync);
    return () => document.removeEventListener('fullscreenchange', sync);
  }, []);
  async function copyLink() {
    try { await navigator.clipboard.writeText(url); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { setCopied(false); }
  }
  function toggleFullscreen() {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void stage.current?.requestFullscreen?.();
  }
  return <main className="micro-public-page">
    <header className="micro-public-header">
      <a href="/" className="micro-public-brand" rel="noreferrer" referrerPolicy="no-referrer"><img src="/favicon.svg" alt="" width="27" height="27" />InvstBot</a>
      <span>{copy.sharePublic}</span>
      <div className="micro-public-actions">
        {url ? <button type="button" className="micro-button" onClick={copyLink}><MicroIcon name="share" size={15} />{copied ? text.copied : text.copyLink}</button> : null}
        {canFullscreen ? <button type="button" className="micro-button" onClick={toggleFullscreen}>{fullscreen ? text.exitFullscreen : text.fullscreen}</button> : null}
      </div>
    </header>
    <div ref={stage} className="micro-public-stage">
      <MicroRuntime key={token} publicToken={token} copy={copy} standalone />
    </div>
    <footer className="micro-public-footer"><span>{text.madeWith}</span><a href="/" rel="noreferrer" referrerPolicy="no-referrer">{text.tryIt}</a></footer>
  </main>;
}

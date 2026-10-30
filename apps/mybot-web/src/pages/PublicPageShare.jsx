import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from '../components/PreferencesProvider.jsx';
import { botPageSharesApi } from '../lib/botPageShares.js';
import { botSharePageText, formatBotShareDate } from '../lib/botSharePageStrings.js';
import { BotMarkdown } from '../lib/markdown.jsx';
import { installPublicShareRobots, removeRedundantPublicH1 } from '../lib/publicSharePresentation.js';
import '../styles/bot-page-shares.css';

export function PublicPageMarkdown({ markdown, title = '' }) {
  return <BotMarkdown text={removeRedundantPublicH1(markdown, title)} withHeadingIds publicShare />;
}

export default function PublicPageShare() {
  const { token = '' } = useParams();
  const { language } = useTranslation();
  const text = (key) => botSharePageText(language, key);
  const [attempt, setAttempt] = useState(0);
  const [view, setView] = useState({ token, phase: 'loading', page: null });
  const current = view.token === token ? view : { phase: 'loading', page: null };

  useEffect(() => installPublicShareRobots(document), []);

  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setView({ token, phase: 'loading', page: null });
    botPageSharesApi.publicRead(token, { signal: controller.signal }).then((page) => {
      if (alive && !controller.signal.aborted) setView({ token, phase: 'ready', page });
    }).catch((error) => {
      if (!alive || controller.signal.aborted) return;
      setView({ token, phase: [400, 404, 410].includes(error?.status) ? 'unavailable' : 'error', page: null });
    });
    return () => { alive = false; controller.abort(); };
  }, [token, attempt]);

  const title = String(current.page?.title || text('untitled'));
  useEffect(() => {
    const previous = document.title;
    document.title = current.phase === 'ready' ? `${title} · InvstBot`
      : current.phase === 'unavailable' ? `${botSharePageText(language, 'unavailable')} · InvstBot` : 'InvstBot';
    return () => { document.title = previous; };
  }, [title, current.phase, language]);
  const date = formatBotShareDate(current.page?.created_at, language);

  return <main className="public-page-share" aria-busy={current.phase === 'loading'}>
    <header className="public-share-header"><a className="public-share-brand" href="/" aria-label={text('home')} rel="noreferrer" referrerPolicy="no-referrer">InvstBot</a><span>{text('publicLabel')}</span></header>
    {current.phase === 'loading' ? <div className="public-share-state" role="status"><span className="public-share-loading" aria-hidden="true" /><p>{text('publicLoading')}</p></div> : null}
    {current.phase === 'unavailable' || current.phase === 'error' ? <section className="public-share-state" role={current.phase === 'error' ? 'alert' : undefined}><h1>{text(current.phase === 'unavailable' ? 'unavailable' : 'publicError')}</h1><p>{text(current.phase === 'unavailable' ? 'unavailableHint' : 'publicErrorHint')}</p><button type="button" onClick={() => setAttempt((value) => value + 1)}>{text('retry')}</button></section> : null}
    {current.phase === 'ready' ? <article className="public-share-document" aria-label={title}>
      <div className="public-share-document-heading"><h1>{title}</h1>{date ? <time dateTime={current.page.created_at}>{date}</time> : null}<p>{text('sourceNote')}</p></div>
      <PublicPageMarkdown markdown={current.page?.markdown} title={title} />
    </article> : null}
  </main>;
}

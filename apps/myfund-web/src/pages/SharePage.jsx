import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import LogoMark from '../components/LogoMark.jsx';
import { shareApi } from '../api/shareApi.js';
import { useTranslation } from '../lib/i18n.js';
import {
  normalizeShareMessages,
  shareHomeHref,
  thinkText,
} from '../lib/sharePage.js';
import '../styles/share-page.css';

function ShareThinkBlock({ text }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <div className="share-think">
      <button
        type="button"
        className={`share-think-toggle${open ? ' is-open' : ''}`}
        data-testid="share-think-toggle"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="share-think-chevron" aria-hidden="true">›</span>
        <span>{t('share.thought')}</span>
      </button>
      {open ? (
        <div className="share-think-body" data-testid="share-think-body">{text}</div>
      ) : null}
    </div>
  );
}

function UserBubble({ content }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const [overflows, setOverflows] = useState(false);
  const textRef = useRef(null);

  useLayoutEffect(() => {
    const el = textRef.current;
    if (!el || expanded) return;
    setOverflows(el.scrollHeight > el.clientHeight + 1);
  }, [content, expanded]);

  return (
    <div className={`share-user-bubble${expanded ? ' is-expanded' : ''}`}>
      <div
        ref={textRef}
        className={`share-user-bubble-text${expanded ? ' is-expanded' : ''}`}
      >
        {content}
      </div>
      {overflows ? (
        <button
          type="button"
          className="share-user-expand"
          data-testid="share-user-expand"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? t('share.collapse') : t('share.expand')}
        </button>
      ) : null}
    </div>
  );
}

function Share404Icon() {
  return (
    <svg className="share-404-icon" viewBox="0 0 168 126" role="img" aria-hidden="true">
      <path
        d="M28 68c0-28 28-46 56-40 22-14 62-6 62 28 0 30-24 46-56 40-28 14-62 4-62-28z"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.2"
        strokeLinejoin="round"
      />
      <ellipse cx="92" cy="60" rx="42" ry="30" fill="none" stroke="currentColor" strokeWidth="1.4" opacity="0.45" />
      <text
        x="84"
        y="74"
        textAnchor="middle"
        fontSize="34"
        fontWeight="600"
        fill="currentColor"
        fontFamily="ui-sans-serif, system-ui, sans-serif"
      >
        404
      </text>
    </svg>
  );
}

function ShareNotFound() {
  const { t } = useTranslation();
  return (
    <div className="share-page share-page-404" data-testid="share-not-found">
      <div className="share-404">
        <Share404Icon />
        <p className="share-404-copy">{t('share.notFound')}</p>
        <a className="share-back-btn" href={shareHomeHref()}>{t('share.backHome')}</a>
      </div>
    </div>
  );
}

function ShareLoading() {
  const { t } = useTranslation();
  return (
    <div className="share-page share-page-loading" data-testid="share-loading" role="status" aria-live="polite">
      <div className="share-skel-wrap">
        <div className="share-skel share-skel-header" />
        <div className="share-skel share-skel-line" />
        <div className="share-skel share-skel-line" />
        <div className="share-skel share-skel-line short" />
        <p className="share-loading-text">{t('common.loading')}</p>
      </div>
    </div>
  );
}

export default function SharePage() {
  const { token } = useParams();
  const { t, language } = useTranslation();
  const [loading, setLoading] = useState(true);
  const [share, setShare] = useState(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(false);
    setShare(null);
    shareApi.publicGet(token)
      .then((data) => {
        if (cancelled) return;
        if (!data) {
          setError(true);
          return;
        }
        setShare(data);
      })
      .catch(() => {
        if (!cancelled) setError(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  if (loading) return <ShareLoading />;
  if (error || !share) return <ShareNotFound />;

  const messages = normalizeShareMessages(share.messages);
  const continueHref = shareHomeHref();

  return (
    <div className="share-page" data-testid="share-page">
      <header className="share-header">
        <div className="share-brand">
          <LogoMark className="share-logo-mark" />
          <span className="share-brand-name">{t('common.appName')}</span>
          {language === 'zh' ? <span className="share-brand-en">myfund</span> : null}
          <span className="share-badge">{t('share.badge')}</span>
        </div>
        <p className="share-slogan">{t('common.slogan')}</p>
        <p className="share-disclaimer">{t('share.disclaimer')}</p>
      </header>
      <main className="share-body">
        {messages.map((message, index) => (
          message.role === 'user' ? (
            <article key={`user-${index}`} className="share-msg share-msg-user" data-testid="share-msg-user">
              <UserBubble content={message.content} />
            </article>
          ) : (
            <article key={`assistant-${index}`} className="share-msg share-msg-assistant" data-testid="share-msg-assistant">
              {thinkText(message) ? <ShareThinkBlock text={message.think} /> : null}
              {message.content ? (
                <div className="msg-body markdown-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{message.content}</ReactMarkdown>
                </div>
              ) : null}
            </article>
          )
        ))}
      </main>
      <a
        className="share-continue"
        href={continueHref}
        data-testid="share-continue"
      >
        {t('share.continue')}
        <span className="share-continue-chevron" aria-hidden="true">›</span>
      </a>
    </div>
  );
}

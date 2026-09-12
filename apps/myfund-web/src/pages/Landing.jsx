/**
 * 未登录落地页（公开页）：不使用 AppShell / Sidebar，不读 token，不调鉴权接口。
 */
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import LogoMark from '../components/LogoMark.jsx';
import { useTranslation } from '../lib/i18n.js';
import '../styles/landing.css';

function SendArrowIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M8 12.5V3.5M8 3.5L3.5 8M8 3.5L12.5 8"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function GroupPopover({ t }) {
  const [open, setOpen] = useState(false);
  const [qrFailed, setQrFailed] = useState(false);
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);

  const show = () => setOpen(true);
  const hideIfLeft = (event) => {
    if (!wrapRef.current?.contains(event.relatedTarget)) setOpen(false);
  };

  return (
    <div
      className="landing-group"
      ref={wrapRef}
      onMouseEnter={show}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        className="landing-group-btn"
        aria-expanded={open}
        aria-haspopup="dialog"
        onFocus={show}
        onBlur={hideIfLeft}
      >
        {t('landing.group')}
      </button>
      {open ? (
        <div
          className="landing-group-pop"
          role="dialog"
          aria-label={t('landing.groupHint')}
        >
          <p className="landing-group-hint">{t('landing.groupHint')}</p>
          {qrFailed ? (
            <div className="landing-qr-fallback">{t('landing.groupPending')}</div>
          ) : (
            <img
              className="landing-qr"
              src="/wechat-group-qr.png"
              alt=""
              onError={() => setQrFailed(true)}
            />
          )}
        </div>
      ) : null}
    </div>
  );
}

export default function Landing() {
  const { t, language, setLanguage } = useTranslation();
  const navigate = useNavigate();
  const [draft, setDraft] = useState('');

  const goLogin = () => {
    navigate('/login');
  };

  return (
    <div className="landing">
      <header className="landing-top">
        <div className="landing-brand">
          <LogoMark className="landing-logo-mark" />
          <span className="landing-brand-name">{t('common.appName')}</span>
        </div>
        <div className="landing-top-actions">
          <GroupPopover t={t} />
          <div className="landing-lang" role="group" aria-label={t('nav.language')}>
            <button
              type="button"
              className={language === 'zh' ? 'is-active' : ''}
              onClick={() => setLanguage('zh')}
            >
              {t('nav.chinese')}
            </button>
            <span className="landing-lang-sep" aria-hidden="true">|</span>
            <button
              type="button"
              className={language === 'en' ? 'is-active' : ''}
              onClick={() => setLanguage('en')}
            >
              {t('landing.langEn')}
            </button>
          </div>
        </div>
      </header>

      <main className="landing-main">
        <p className="landing-announcement">{t('landing.announcement')}</p>
        <h1 className="landing-tagline">{t('landing.tagline')}</h1>
        <form
          className="landing-composer"
          onSubmit={(event) => {
            event.preventDefault();
            goLogin();
          }}
        >
          <input
            className="landing-input"
            type="text"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder={t('landing.placeholder')}
            aria-label={t('landing.placeholder')}
            autoComplete="off"
          />
          <button type="submit" className="landing-send" aria-label={t('chat.send')}>
            <SendArrowIcon />
          </button>
        </form>
        <div className="landing-ctas">
          <button type="button" className="landing-cta landing-cta-primary" onClick={goLogin}>
            {t('landing.chatCta')}
          </button>
          <button type="button" className="landing-cta landing-cta-secondary" onClick={goLogin}>
            {t('landing.consoleCta')}
          </button>
        </div>
      </main>
    </div>
  );
}

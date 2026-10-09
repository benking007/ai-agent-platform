/**
 * 未登录落地页（公开页）：不使用 AppShell / Sidebar，不读 token，不调鉴权接口。
 */
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import CoinBackground from '../components/CoinBackground.jsx';
import LogoMark from '../components/LogoMark.jsx';
import DesktopDownload from '../components/DesktopDownload.jsx';
import { useTranslation } from '../lib/i18n.js';
import '../styles/landing.css';

// 交流群入口：暂时隐藏，改 true 恢复
const SHOW_LANDING_GROUP = false;

function SendArrowIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 16 16" fill="none" aria-hidden="true">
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

function ChatBubbleIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M6.8 18.2 4.5 19.8V7.4A2.4 2.4 0 0 1 6.9 5h10.2A2.4 2.4 0 0 1 19.5 7.4v7.3a2.4 2.4 0 0 1-2.4 2.4H6.8Z"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinejoin="round"
      />
      <path
        d="M8.4 10h7.2M8.4 13.1h4.4"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
    </svg>
  );
}

function ConsoleIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect
        x="3.6"
        y="4.6"
        width="16.8"
        height="14.8"
        rx="2.2"
        stroke="currentColor"
        strokeWidth="1.7"
      />
      <path
        d="M7.2 9.4 9.7 11.8 7.2 14.2"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M12.1 14.3H16.6"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
    </svg>
  );
}

const LANDING_SCROLL_LOCK = 'landing-scroll-lock';
let landingScrollLockCount = 0;

function acquireLandingScrollLock() {
  landingScrollLockCount += 1;
  document.documentElement.classList.add(LANDING_SCROLL_LOCK);
}

function releaseLandingScrollLock() {
  landingScrollLockCount = Math.max(0, landingScrollLockCount - 1);
  if (landingScrollLockCount === 0) {
    document.documentElement.classList.remove(LANDING_SCROLL_LOCK);
  }
}

function syncLandingVisualViewport(el) {
  if (!el) return;
  const vv = window.visualViewport;
  if (!vv) {
    el.style.removeProperty('--landing-vvh');
    return;
  }
  // 软键盘会压缩 visual viewport；用它约束 .landing 高度，避免 overflow:hidden +
  // 100dvh 把输入框顶在键盘后且页面无法上滚。变量挂在 .landing 上，不改 html style。
  if (vv.height < window.innerHeight - 40) {
    el.style.setProperty('--landing-vvh', `${Math.round(vv.height)}px`);
    return;
  }
  el.style.removeProperty('--landing-vvh');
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
  const landingRef = useRef(null);
  const [draft, setDraft] = useState('');

  useEffect(() => {
    const el = landingRef.current;
    const onViewport = () => syncLandingVisualViewport(el);
    acquireLandingScrollLock();
    onViewport();
    const vv = window.visualViewport;
    vv?.addEventListener('resize', onViewport);
    vv?.addEventListener('scroll', onViewport);
    window.addEventListener('orientationchange', onViewport);
    return () => {
      vv?.removeEventListener('resize', onViewport);
      vv?.removeEventListener('scroll', onViewport);
      window.removeEventListener('orientationchange', onViewport);
      el?.style.removeProperty('--landing-vvh');
      releaseLandingScrollLock();
    };
  }, []);

  const goLogin = () => {
    navigate('/login');
  };

  return (
    <div className="landing" ref={landingRef}>
      <CoinBackground />
      <header className="landing-top">
        <Link to="/" className="landing-brand" aria-label={t('landing.home')}>
          <LogoMark className="landing-logo-mark" />
          <span className="landing-brand-text">
            myfund<sup className="logo-domain">.work</sup>
          </span>
        </Link>
        <div className="landing-top-actions">
          <DesktopDownload placement="inline" />
          {SHOW_LANDING_GROUP && <GroupPopover t={t} />}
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
            <ChatBubbleIcon />
            {t('landing.chatCta')}
          </button>
          <button type="button" className="landing-cta landing-cta-secondary" onClick={goLogin}>
            <ConsoleIcon />
            {t('landing.consoleCta')}
          </button>
        </div>
      </main>
    </div>
  );
}

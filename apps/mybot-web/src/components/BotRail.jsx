import { useEffect, useRef, useState } from 'react';
import LazyDialog from './LazyDialog.jsx';
import { Link, useNavigate } from 'react-router-dom';
import { connectorsApi, getToken, subscribeConnections } from '../api.js';
import { isRailBusy } from '../lib/botActivity.js';
import { notifyControlState, setBrowserNotifyEnabled } from '../lib/browserNotify.js';
import {
  offlinePushNote,
  offlinePushSupported,
  readOfflinePushState,
  setOfflinePushEnabled,
  setPushAllFinishes,
} from '../lib/webPush.js';
import { botBlurb } from '../lib/botIcon.js';
import { applyRailIntro, hoverFromTouch } from '../lib/railIntro.js';
import BotFace from './BotFace.jsx';
import ConnectorMarket from './ConnectorMarket.jsx';
import NewBot from '../pages/NewBot.jsx';
import { useBotActivity } from './BotActivityProvider.jsx';
import { usePreferences } from './PreferencesProvider.jsx';

const loadChannelsDialog = () => import('../features/automations/components/ChannelsDialog.jsx');

const LANGUAGE_OPTIONS = [
  { value: 'zh', labelKey: 'menu.langZh' },
  { value: 'en', labelKey: 'menu.langEn' },
];

const THEME_OPTIONS = [
  { value: 'light', labelKey: 'menu.themeLight' },
  { value: 'dark', labelKey: 'menu.themeDark' },
  { value: 'system', labelKey: 'menu.themeSystem' },
];

function ChoiceGroup({ label, value, options, onChange }) {
  return (
    <div className="rail-menu-setting">
      <p className="rail-menu-label">{label}</p>
      <div className="rail-choice" role="radiogroup" aria-label={label}>
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={value === option.value}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function GridIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="3" width="7" height="7" rx="1" />
      <rect x="3" y="14" width="7" height="7" rx="1" />
      <path d="M17.5 14v7M14 17.5h7" />
    </svg>
  );
}

function AddIcon() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
      <path d="M12 3v18M3 12h18" />
    </svg>
  );
}

function accountInitial() {
  // Display-only hint from the signed-in session; authorization stays server-side.
  try {
    const payload = getToken().split('.')[1];
    const base64 = payload.replace(/-/g, '+').replace(/_/g, '/');
    const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0));
    const user = JSON.parse(new TextDecoder().decode(bytes));
    const name = String(user.display_name || user.username || '').trim();
    return Array.from(name)[0]?.toLocaleUpperCase() || '';
  } catch {
    return '';
  }
}

function ProfileIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <circle cx="12" cy="8.2" r="3.2" />
      <path d="M5 19.2c1.4-3.2 3.8-4.6 7-4.6s5.6 1.4 7 4.6" />
    </svg>
  );
}

function railLabel(name, busy, unread, t) {
  const bits = [name];
  if (busy) bits.push(t('rail.busy'));
  if (unread) bits.push(t('rail.unread'));
  return bits.join('，');
}

export default function BotRail({
  bots,
  activeId,
  creating = false,
  marketActive = false,
  marketInitial = false,
  open = false,
  localBusyId = null,
  onClose,
  onMarketClose,
  onBotCreated,
  onLogout,
}) {
  const navigate = useNavigate();
  const { activity, isUnread, rememberBots } = useBotActivity();
  const { t, language, themePreference, setLanguage, setThemePreference } = usePreferences();
  const [introState, setIntroState] = useState({ intro: null, suppressId: null });
  const [accountOpen, setAccountOpen] = useState(false);
  const [channelsOpen, setChannelsOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(creating);

  const [initial] = useState(accountInitial);
  const [connectedCount, setConnectedCount] = useState(0);
  const [marketOpen, setMarketOpen] = useState(Boolean(marketInitial));
  const [notify, setNotify] = useState(() => notifyControlState());
  const [push, setPush] = useState(() => {
    const supported = offlinePushSupported();
    return {
      supported,
      configured: false,
      ready: true,
      enabled: false,
      allFinishes: false,
      permission: supported ? 'default' : 'unsupported',
      busy: false,
    };
  });
  const touchLock = useRef(false);
  const touchTimer = useRef(0);
  const accountRef = useRef(null);
  const accountButtonRef = useRef(null);
  const intro = introState.intro;
  const introBot = bots.find((item) => String(item.id) === String(intro?.id));
  const hasUnreadNotifications = bots.some((item) => isUnread(item.id));

  useEffect(() => { if (creating) setCreateOpen(true); }, [creating]);

  useEffect(() => {
    rememberBots(bots);
  }, [bots, rememberBots]);

  useEffect(() => {
    let generation = 0;
    let cancelled = false;
    function load() {
      const current = ++generation;
      connectorsApi.connections()
        .then((data) => {
          if (!cancelled && current === generation) {
            setConnectedCount(Number(data?.connected_count) || 0);
          }
        })
        .catch(() => {});
    }
    load();
    const unsubscribe = subscribeConnections(load);
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, []);

  useEffect(() => {
    setIntroState((current) => applyRailIntro(current, { type: 'route' }));
  }, [activeId]);

  useEffect(() => {
    setIntroState((current) => applyRailIntro(current, { type: 'drawer', open }));
  }, [open]);

  useEffect(() => () => window.clearTimeout(touchTimer.current), []);

  useEffect(() => {
    if (!accountOpen) return undefined;
    function onPointerDown(event) {
      if (!accountRef.current?.contains(event.target)) setAccountOpen(false);
    }
    function onKeyDown(event) {
      if (event.key !== 'Escape') return;
      setAccountOpen(false);
      accountButtonRef.current?.focus();
    }
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [accountOpen]);

  useEffect(() => {
    if (!accountOpen) return undefined;
    let cancelled = false;
    readOfflinePushState().then((next) => {
      if (!cancelled) setPush((prev) => ({ ...next, busy: prev.busy }));
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [accountOpen]);

  function showIntro(id, event) {
    const touch = hoverFromTouch(event, touchLock.current);
    let top;
    let left;
    if (!touch) {
      const rect = event.currentTarget.getBoundingClientRect();
      top = rect.top + rect.height / 2;
      left = rect.right + 12;
    }
    setIntroState((current) => applyRailIntro(current, { type: 'show', id, top, left, touch }));
    if (!touch) setAccountOpen(false);
  }

  function hideIntro(id) {
    setIntroState((current) => applyRailIntro(current, { type: 'hide', id }));
  }

  function markTouch() {
    touchLock.current = true;
    window.clearTimeout(touchTimer.current);
    touchTimer.current = window.setTimeout(() => {
      touchLock.current = false;
    }, 1200);
    setIntroState((current) => applyRailIntro(current, { type: 'touch' }));
  }

  function chooseBot(id) {
    setIntroState((current) => applyRailIntro(current, { type: 'select', id }));
    onClose?.();
  }

  function toggleAccount() {
    setAccountOpen((prev) => {
      const next = !prev;
      if (next) setNotify(notifyControlState());
      return next;
    });
  }

  async function toggleNotify() {
    const next = await setBrowserNotifyEnabled(!notify.enabled);
    setNotify(next);
  }

  async function togglePush() {
    setPush((prev) => ({ ...prev, busy: true }));
    try {
      const next = await setOfflinePushEnabled(!push.enabled);
      setPush({ ...next, busy: false });
    } catch {
      setPush((prev) => ({ ...prev, busy: false }));
    }
  }

  async function toggleAllFinishes() {
    setPush((prev) => ({ ...prev, busy: true }));
    try {
      const next = await setPushAllFinishes(!push.allFinishes);
      setPush({ ...next, busy: false });
    } catch {
      setPush((prev) => ({ ...prev, busy: false }));
    }
  }

  async function logout() {
    try {
      await setOfflinePushEnabled(false);
    } catch {
      /* 退订失败不拦住退出 */
    }
    onLogout?.();
  }

  const pushNote = offlinePushNote(push, {
    permissionDeniedNoted: notify.permission === 'denied',
    language,
  });
  const pushBlocked = Boolean(
    push.busy
    || !push.supported
    || !push.configured
    || push.ready === false
    || push.permission === 'denied'
    || push.permission === 'unsupported',
  );

  return (
    <>
      <aside className={`bot-rail${open ? ' open' : ''}`} aria-label={t('rail.list')}>
        <div className="rail-list">
          {bots.map((item) => {
            const active = String(item.id) === String(activeId);
            const shown = String(intro?.id) === String(item.id);
            const live = isRailBusy(activity, item.id, localBusyId);
            const unread = isUnread(item.id);
            return (
              <div
                key={item.id}
                className={`rail-item${active ? ' on' : ''}${unread ? ' unread' : ''}`}
                onMouseEnter={(event) => showIntro(item.id, event)}
                onMouseLeave={() => hideIntro(item.id)}
                onTouchStart={markTouch}
              >
                <Link
                  to={`/${item.id}`}
                  className={`rail-icon${active ? ' on' : ''}`}
                  data-gaze-root=""
                  aria-current={active ? 'page' : undefined}
                  aria-label={railLabel(item.name, live, unread, t)}
                  aria-describedby={shown ? `bot-intro-${item.id}` : undefined}
                  onFocus={(event) => showIntro(item.id, event)}
                  onBlur={() => hideIntro(item.id)}
                  onClick={() => chooseBot(item.id)}
                >
                  <BotFace bot={item} size="md" animated={live} />
                </Link>
                {unread ? <span className="rail-unread-dot" aria-hidden="true" /> : null}
              </div>
            );
          })}
        </div>
        <div className="rail-foot">
          <button
            type="button"
            className={`rail-btn add${createOpen ? ' on' : ''}`}
            data-rail="new"
            aria-label={t('rail.newBot')}
            title={t('rail.newBot')}
            aria-haspopup="dialog"
            aria-expanded={createOpen}
            onClick={() => { setAccountOpen(false); onClose?.(); setCreateOpen(true); }}
          >
            <AddIcon />
          </button>
          {createOpen ? (
            <NewBot
              onClose={() => {
                setCreateOpen(false);
                if (creating) navigate(bots[0] ? `/${bots[0].id}` : '/', { replace: true });
              }}
              onCreated={(bot) => {
                onBotCreated?.(bot);
                setCreateOpen(false);
                navigate(`/${bot.id}`, { replace: creating });
              }}
            />
          ) : null}
          <button
            type="button"
            className={`rail-btn connectors${marketOpen || marketActive ? ' on' : ''}`}
            data-rail="connectors"
            aria-label={connectedCount > 0 ? t('rail.connectorsCount', { count: connectedCount }) : t('rail.connectors')}
            aria-haspopup="dialog"
            aria-expanded={marketOpen}
            title={connectedCount > 0 ? t('rail.connectorsCount', { count: connectedCount }) : t('rail.connectors')}
            onClick={() => {
              setAccountOpen(false);
              onClose?.();
              setMarketOpen(true);
            }}
          >
            <GridIcon />
          </button>
          <ConnectorMarket
            open={marketOpen}
            onClose={() => {
              setMarketOpen(false);
              onMarketClose?.();
            }}
          />
          <div className="rail-account" ref={accountRef}>
            <button
              type="button"
              className={`rail-btn profile${accountOpen ? ' on' : ''}`}
              ref={accountButtonRef}
              data-rail="account"
              aria-label={hasUnreadNotifications ? `${t('menu.account')}，${t('rail.unread')}` : t('menu.account')}
              aria-haspopup="menu"
              aria-expanded={accountOpen}
              title={t('menu.account')}
              onClick={toggleAccount}
            >
              <span className="rail-avatar" aria-hidden="true">{initial || <ProfileIcon />}</span>
              {hasUnreadNotifications ? <span className="rail-account-status" aria-hidden="true" /> : null}
            </button>
            {accountOpen ? (
              <div className="rail-menu" role="menu">
                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={notify.enabled}
                  disabled={notify.permission === 'unsupported'}
                  onClick={() => { void toggleNotify(); }}
                >
                  {notify.enabled ? t('menu.notifyOn') : t('menu.notifyOff')}
                </button>
                {notify.permission === 'denied' ? (
                  <p className="rail-menu-note">{t('menu.notifyDenied')}</p>
                ) : null}
                {notify.permission === 'unsupported' ? (
                  <p className="rail-menu-note">{t('menu.notifyUnsupported')}</p>
                ) : null}
                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={push.enabled}
                  disabled={pushBlocked}
                  onClick={() => { void togglePush(); }}
                >
                  {push.enabled ? t('menu.pushOn') : t('menu.pushOff')}
                </button>
                {push.enabled ? (
                  <button
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={push.allFinishes}
                    disabled={push.busy}
                    onClick={() => { void toggleAllFinishes(); }}
                  >
                    {push.allFinishes ? t('menu.pushAllOn') : t('menu.pushAllOff')}
                  </button>
                ) : null}
                {pushNote ? <p className="rail-menu-note">{pushNote}</p> : null}
                <ChoiceGroup
                  label={t('menu.language')}
                  value={language}
                  options={LANGUAGE_OPTIONS.map((option) => ({
                    value: option.value,
                    label: t(option.labelKey),
                  }))}
                  onChange={setLanguage}
                />
                <ChoiceGroup
                  label={t('menu.appearance')}
                  value={themePreference}
                  options={THEME_OPTIONS.map((option) => ({
                    value: option.value,
                    label: t(option.labelKey),
                  }))}
                  onChange={setThemePreference}
                />
                <button type="button" role="menuitem" onClick={() => { setAccountOpen(false); onClose?.(); setChannelsOpen(true); }}>{t('schedule.manageChannels')}</button>
                <button type="button" role="menuitem" onClick={() => { void logout(); }}>
                  {t('menu.logout')}
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </aside>
      {channelsOpen ? <LazyDialog load={loadChannelsDialog} title={t('schedule.manageChannels')} onClose={() => setChannelsOpen(false)} /> : null}
      {open ? <div className="rail-backdrop" onClick={() => onClose?.()} /> : null}
      {intro && introBot ? (
        <div
          id={`bot-intro-${introBot.id}`}
          className="bot-intro"
          role="tooltip"
          style={{ top: intro.top, left: intro.left }}
        >
          <div className="bot-intro-title">
            <BotFace
              bot={introBot}
              size="sm"
              animated={isRailBusy(activity, introBot.id, localBusyId)}
            />
            <strong>{introBot.name}</strong>
          </div>
          <p className="bot-intro-copy">{botBlurb(introBot)}</p>
        </div>
      ) : null}
    </>
  );
}

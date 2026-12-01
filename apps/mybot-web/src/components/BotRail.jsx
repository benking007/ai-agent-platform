import { useEffect, useRef, useState } from 'react';
import LazyDialog from './LazyDialog.jsx';
import { globalSearchLoadingShell, settingsLoadingShell } from './lazyDialogShells.js';
import { Link, useLocation, useNavigate } from 'react-router-dom';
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
import { railReplyTitle } from '../lib/railPreview.js';
import { applyRailIntro, hoverFromTouch } from '../lib/railIntro.js';
import BotFace from './BotFace.jsx';
import ConnectorMarket from './ConnectorMarket.jsx';
import NewBot from '../pages/NewBot.jsx';
import { useBotActivity } from './BotActivityProvider.jsx';
import { usePreferences } from './PreferencesProvider.jsx';
import { showAdminEntry } from '../lib/adminPayload.js';
import PanelResizeHandle from './PanelResizeHandle.jsx';
import AccountAvatar from './AccountAvatar.jsx';
import { accountApi, readAccountProfile } from '../lib/accountApi.js';
import MicroIcon from '../features/microResearch/MicroIcon.jsx';
import '../features/microResearch/microResearch.css';

const loadChannelsDialog = () => import('../features/automations/components/ChannelsDialog.jsx');
const loadSettingsDialog = () => import('./SettingsDialog.jsx');
const loadGlobalSearchDialog = () => import('./GlobalSearchDialog.jsx');
const loadMicroResearch = () => import('../features/microResearch/MicroResearch.jsx');

function SearchIcon() {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></svg>;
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

function AdminIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <path d="M12 3.5 4.5 6.4v5.2c0 4.4 3.1 7.4 7.5 8.9 4.4-1.5 7.5-4.5 7.5-8.9V6.4L12 3.5Z" />
      <path d="M9.2 12.1 11 13.9l3.8-4.2" />
    </svg>
  );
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
  width = 88,
  maxWidth = 400,
  onResize,
  compact = false,
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const { activity, isUnread, rememberBots } = useBotActivity();
  const { t, language } = usePreferences();
  const [introState, setIntroState] = useState({ intro: null, suppressId: null });
  const [accountOpen, setAccountOpen] = useState(false);
  const [channelsOpen, setChannelsOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(creating);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [microOpen, setMicroOpen] = useState(false);
  const [profile, setProfile] = useState(readAccountProfile);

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
  const settingsFocusFrame = useRef(0);
  const intro = introState.intro;
  const introBot = bots.find((item) => String(item.id) === String(intro?.id));
  const hasUnreadNotifications = bots.some((item) => isUnread(item.id));
  const expanded = width >= 240 || (compact && open);
  // Keep the bot list first in a narrow rail, including the mobile drawer.
  // Expanded desktop rails keep their search/create controls in the header.
  const bottomActions = compact || !expanded;
  const adminOn = location.pathname === '/admin' || location.pathname.startsWith('/admin/');
  const adminLabel = language === 'en' ? 'Admin' : '管理';
  const searchLabel = language === 'en' ? 'Search' : '搜索';
  const settingsLabel = language === 'en' ? 'Settings' : '设置';

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const updated = (event) => setProfile(event.detail || readAccountProfile());
    window.addEventListener('mybot:profile-updated', updated);
    accountApi.profile({ signal: controller.signal }).then((next) => { if (!cancelled) setProfile(next); }).catch(() => {});
    return () => { cancelled = true; controller.abort(); window.removeEventListener('mybot:profile-updated', updated); };
  }, []);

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

  useEffect(() => () => {
    window.clearTimeout(touchTimer.current);
    window.cancelAnimationFrame(settingsFocusFrame.current);
  }, []);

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
    if (expanded) return;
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

  function closeSettings() {
    setSettingsOpen(false);
    settingsFocusFrame.current = window.requestAnimationFrame(() => {
      const target = compact ? document.querySelector('.rail-toggle') : accountButtonRef.current;
      target?.focus({ preventScroll: true });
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
  const railActions = (
    <div className={bottomActions ? 'rail-bottom-actions' : 'rail-head'}>
      <button type="button" className="rail-btn search" data-rail="search" aria-label={searchLabel} title={searchLabel} aria-haspopup="dialog" onPointerEnter={() => { void loadGlobalSearchDialog(); }} onClick={() => { setAccountOpen(false); setSearchOpen(true); }}><SearchIcon /></button>
      <button
        type="button"
        className={`rail-btn add${createOpen ? ' on' : ''}`}
        data-rail="new"
        aria-label={t('rail.newBot')}
        title={t('rail.newBot')}
        aria-haspopup="dialog"
        aria-expanded={createOpen}
        onClick={() => { setAccountOpen(false); onClose?.(); setCreateOpen(true); }}
      ><AddIcon /></button>
    </div>
  );

  return (
    <>
      <aside id="bot-rail" className={`bot-rail${open ? ' open' : ''}${expanded ? ' rail-expanded' : ''}`} aria-label={t('rail.list')} aria-hidden={compact && !open ? true : undefined} inert={compact && !open ? '' : undefined}>
        {!bottomActions ? railActions : null}
        <div className="rail-list">
          {bots.map((item) => {
            const active = String(item.id) === String(activeId);
            const shown = String(intro?.id) === String(item.id);
            const live = isRailBusy(activity, item.id, localBusyId);
            const unread = isUnread(item.id);
            const preview = railReplyTitle(item.latest_reply) || (language === 'en' ? 'Start a conversation' : '开始对话');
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
                  <span className="rail-copy"><strong title={item.name}>{item.name}</strong><span title={preview}>{preview}</span></span>
                </Link>
                {unread ? <span className="rail-unread-dot" aria-hidden="true" /> : null}
              </div>
            );
          })}
        </div>
        <div className={`rail-foot${bottomActions ? ' has-bottom-actions' : ''}`}>
          {bottomActions ? railActions : null}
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
          {showAdminEntry(profile) ? (
            <Link to="/admin" className={`rail-btn rail-admin${adminOn ? ' on' : ''}`} data-rail="admin" data-testid="rail-admin" aria-label={adminLabel} title={adminLabel} aria-current={adminOn ? 'page' : undefined} onClick={() => { setAccountOpen(false); onClose?.(); }}>
              <AdminIcon />
              <span className="rail-admin-copy">{adminLabel}</span>
            </Link>
          ) : null}
          <button type="button" className={`rail-btn micro-research-entry${microOpen ? ' on' : ''}`} data-rail="micro-research" aria-label={language === 'en' ? 'Micro research' : '微投研'} title={language === 'en' ? 'Micro research' : '微投研'} aria-haspopup="dialog" aria-expanded={microOpen} onClick={() => { setAccountOpen(false); onClose?.(); setMicroOpen(true); }}><MicroIcon /><span className="rail-micro-copy">{language === 'en' ? 'Micro research' : '微投研'}</span></button>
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
            <span className="rail-connectors-copy">{t('rail.connectors')}</span>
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
              <span className="rail-avatar" aria-hidden="true">{profile ? <AccountAvatar profile={profile} /> : initial || <ProfileIcon />}</span>
              {hasUnreadNotifications ? <span className="rail-account-status" aria-hidden="true" /> : null}
            </button>
            {accountOpen ? (
              <div className="rail-menu" role="menu">
                <button type="button" role="menuitem" onPointerEnter={() => { void loadSettingsDialog(); }} onClick={() => { setAccountOpen(false); onClose?.(); setSettingsOpen(true); }}>{settingsLabel}</button>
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
                <button type="button" role="menuitem" onClick={() => { setAccountOpen(false); onClose?.(); setChannelsOpen(true); }}>{t('schedule.manageChannels')}</button>
                <button type="button" role="menuitem" onClick={() => { void logout(); }}>
                  {t('menu.logout')}
                </button>
              </div>
            ) : null}
          </div>
        </div>
        {!compact && onResize ? <PanelResizeHandle side="left" value={width} minimum={88} maximum={maxWidth} onResize={onResize} label={language === 'en' ? 'Resize bot sidebar' : '调整机器人侧栏宽度'} controls="bot-rail" /> : null}
      </aside>
      {searchOpen ? <LazyDialog load={loadGlobalSearchDialog} Fallback={globalSearchLoadingShell} title={searchLabel} onClose={() => setSearchOpen(false)} /> : null}
      {settingsOpen ? <LazyDialog load={loadSettingsDialog} Fallback={settingsLoadingShell} title={settingsLabel} onLogout={logout} onClose={closeSettings} /> : null}
      {channelsOpen ? <LazyDialog load={loadChannelsDialog} title={t('schedule.manageChannels')} onClose={() => setChannelsOpen(false)} /> : null}
      {microOpen ? <LazyDialog load={loadMicroResearch} title={language === 'en' ? 'Micro research' : '微投研'} botId={activeId} onClose={() => setMicroOpen(false)} /> : null}
      {open ? <div className="rail-backdrop" onClick={() => onClose?.()} /> : null}
      {!expanded && intro && introBot ? (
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

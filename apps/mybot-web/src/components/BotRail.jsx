import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { connectorsApi, subscribeConnections } from '../api.js';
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
import { useBotActivity } from './BotActivityProvider.jsx';

function GridIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <rect x="3" y="3" width="7" height="7" rx="2" />
      <rect x="14" y="3" width="7" height="7" rx="2" />
      <rect x="3" y="14" width="7" height="7" rx="2" />
      <rect x="14" y="14" width="7" height="7" rx="2" />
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

function railLabel(name, busy, unread) {
  const bits = [name];
  if (busy) bits.push('进行中');
  if (unread) bits.push('有未读');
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
  onLogout,
}) {
  const { activity, isUnread, rememberBots } = useBotActivity();
  const [introState, setIntroState] = useState({ intro: null, suppressId: null });
  const [accountOpen, setAccountOpen] = useState(false);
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
  const intro = introState.intro;
  const introBot = bots.find((item) => String(item.id) === String(intro?.id));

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
      <aside className={`bot-rail${open ? ' open' : ''}`} aria-label="bot 列表">
        <div className="rail-list">
          {bots.map((item) => {
            const active = String(item.id) === String(activeId);
            const shown = String(intro?.id) === String(item.id);
            const busy = isRailBusy(activity, item.id, localBusyId);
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
                  aria-current={active ? 'page' : undefined}
                  aria-label={railLabel(item.name, busy, unread)}
                  aria-describedby={shown ? `bot-intro-${item.id}` : undefined}
                  onFocus={(event) => showIntro(item.id, event)}
                  onBlur={() => hideIntro(item.id)}
                  onClick={() => chooseBot(item.id)}
                >
                  <BotFace bot={item} size="md" busy={busy} animated={busy} />
                </Link>
                {unread ? <span className="rail-unread-dot" aria-hidden="true" /> : null}
              </div>
            );
          })}
        </div>
        <div className="rail-foot">
          <Link
            to="/new"
            className={`rail-btn add${creating ? ' on' : ''}`}
            aria-label="新 bot"
            title="新 bot"
            onClick={() => chooseBot(null)}
          >
            +
          </Link>
          <button
            type="button"
            className={`rail-btn${marketOpen || marketActive ? ' on' : ''}`}
            aria-label="连接应用"
            aria-haspopup="dialog"
            aria-expanded={marketOpen}
            title={connectedCount > 0 ? `连接应用，已连接 ${connectedCount}` : '连接应用'}
            onClick={() => {
              setAccountOpen(false);
              onClose?.();
              setMarketOpen(true);
            }}
          >
            <GridIcon />
            {connectedCount > 0 ? (
              <span className="rail-connect-count">{connectedCount}</span>
            ) : null}
          </button>
          <ConnectorMarket
            open={marketOpen}
            onClose={() => {
              setMarketOpen(false);
              onMarketClose?.();
            }}
          />
          <div className="rail-account">
            <button
              type="button"
              className={`rail-btn profile${accountOpen ? ' on' : ''}`}
              aria-label="账户"
              aria-expanded={accountOpen}
              title="账户"
              onClick={toggleAccount}
            >
              <ProfileIcon />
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
                  {notify.enabled ? '系统通知已开启' : '开启系统通知'}
                </button>
                {notify.permission === 'denied' ? (
                  <p className="rail-menu-note">浏览器已拦截通知，可在站点设置里改为允许。</p>
                ) : null}
                {notify.permission === 'unsupported' ? (
                  <p className="rail-menu-note">当前浏览器不支持系统通知。</p>
                ) : null}
                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={push.enabled}
                  disabled={pushBlocked}
                  onClick={() => { void togglePush(); }}
                >
                  {push.enabled ? '关页后推送已开启' : '关页后推送'}
                </button>
                {push.enabled ? (
                  <button
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={push.allFinishes}
                    disabled={push.busy}
                    onClick={() => { void toggleAllFinishes(); }}
                  >
                    {push.allFinishes ? '全部终态也推送已开启' : '全部终态也推送'}
                  </button>
                ) : null}
                {pushNote ? <p className="rail-menu-note">{pushNote}</p> : null}
                <button type="button" role="menuitem" onClick={() => { void logout(); }}>
                  退出登录
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </aside>
      {open ? <div className="rail-backdrop" onClick={() => onClose?.()} /> : null}
      {intro && introBot ? (
        <div
          id={`bot-intro-${introBot.id}`}
          className="bot-intro"
          role="tooltip"
          style={{ top: intro.top, left: intro.left }}
        >
          <BotFace
            bot={introBot}
            size="sm"
            busy={isRailBusy(activity, introBot.id, localBusyId)}
            animated={isRailBusy(activity, introBot.id, localBusyId)}
          />
          <div className="bot-intro-copy">
            <strong>{introBot.name}</strong>
            <p>{botBlurb(introBot)}</p>
          </div>
        </div>
      ) : null}
    </>
  );
}

import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, NavLink, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import {
  authApi,
  chatApi,
  getToken,
  notifySessionsChanged,
  readCachedUser,
  resolveAvatarImageSrc,
  SESSIONS_CHANGED,
  USER_CHANGED,
  userApi,
} from '../api/client.js';
import {
  readSidebarAdminOpenPref,
  sidebarAsideClassNames,
  writeSidebarAdminOpenPref,
} from '../lib/sidebarLayout.js';
import { sessionIndicatorKind } from '../lib/sessionStatus.js';
import { useTranslation } from '../lib/i18n.js';
import LogoMark from './LogoMark.jsx';

function IconPen() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M3 13l.8-3.2L11.5 2.1a1.4 1.4 0 012 2L5.8 11.8 3 13z" strokeLinejoin="round" />
      <path d="M10.2 3.4l2.4 2.4" />
    </svg>
  );
}

function IconList() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M3 4h10M3 8h10M3 12h7" strokeLinecap="round" />
    </svg>
  );
}

function IconClock() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 5v3.2L10.2 10" strokeLinecap="round" />
    </svg>
  );
}

function IconSettings() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="8" cy="8" r="1.9" />
      <path d="M8 1.8v1.6M8 12.6v1.6M1.8 8h1.6M12.6 8h1.6M3.6 3.6l1.1 1.1M11.3 11.3l1.1 1.1M12.4 3.6l-1.1 1.1M4.7 11.3l-1.1 1.1" />
    </svg>
  );
}

function IconLibrary() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <rect x="2.5" y="2.5" width="11" height="11" rx="1.4" />
      <path d="M5 6h6M5 8.5h6M5 11h3.5" strokeLinecap="round" />
    </svg>
  );
}

function IconCpu() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <rect x="4" y="4" width="8" height="8" rx="1.2" />
      <path d="M6.5 1.8v2M9.5 1.8v2M6.5 12.2v2M9.5 12.2v2M1.8 6.5h2M1.8 9.5h2M12.2 6.5h2M12.2 9.5h2" strokeLinecap="round" />
      <path d="M6.5 6.5h3v3h-3z" />
    </svg>
  );
}

function IconUsers() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="6.2" cy="5.3" r="2.2" />
      <path d="M2.7 13c.2-2.2 1.4-3.4 3.5-3.4S9.5 10.8 9.7 13" strokeLinecap="round" />
      <path d="M10.5 3.6a2 2 0 010 3.9M11.1 9.8c1.3.2 2.1 1.2 2.3 2.9" strokeLinecap="round" />
    </svg>
  );
}

function IconFileText() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M4 2.5h5l3 3v8H4z" strokeLinejoin="round" />
      <path d="M9 2.5v3h3M6 8h4M6 10.5h4" strokeLinecap="round" />
    </svg>
  );
}

function IconFactors() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <circle cx="4" cy="4" r="1.5" />
      <circle cx="12" cy="4" r="1.5" />
      <circle cx="8" cy="12" r="1.5" />
      <path d="M5.4 4.7l1.8 5.7M10.6 4.7l-1.8 5.7M5.5 4h5" strokeLinecap="round" />
    </svg>
  );
}

function IconSearch() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" strokeWidth="1.6">
      <circle cx="8" cy="8" r="5.2" />
      <path d="M12.2 12.2L16 16" strokeLinecap="round" />
    </svg>
  );
}

function IconPin({ filled = false }) {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill={filled ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.5">
      <path d="M10.2 2.4l3.4 3.4-1.2.6-1.6 3.4-2.2-2.2-3.4 1.6 4.6 4.6 1.6-3.4 2.2-2.2.6-1.2z" strokeLinejoin="round" />
      <path d="M6.4 9.6L3 14" strokeLinecap="round" />
    </svg>
  );
}

function IconMore() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor">
      <circle cx="3.5" cy="8" r="1.2" />
      <circle cx="8" cy="8" r="1.2" />
      <circle cx="12.5" cy="8" r="1.2" />
    </svg>
  );
}

const NAV_ITEMS = [
  { to: '/', labelKey: 'nav.newTask', icon: <IconPen />, end: true, section: 'business' },
  { to: '/watchlist', labelKey: 'nav.watchlist', icon: <IconList />, section: 'business' },
  { to: '/automations', labelKey: 'nav.automations', icon: <IconClock />, section: 'business' },
  { to: '/skillpubs', labelKey: 'nav.skillpubs', icon: <IconCpu />, section: 'business', badge: 'new' },
  { to: '/artifacts', labelKey: 'nav.artifacts', icon: <IconLibrary />, section: 'business' },
  { to: '/templates', labelKey: 'nav.templates', icon: <IconLibrary />, adminOnly: true, section: 'admin' },
  { to: '/admin/automations', labelKey: 'nav.automationAdmin', icon: <IconClock />, adminOnly: true, section: 'admin' },
  { to: '/admin/harness', labelKey: 'nav.harnessConfig', icon: <IconCpu />, adminOnly: true, section: 'admin' },
  { to: '/admin/models', labelKey: 'nav.models', icon: <IconCpu />, adminOnly: true, section: 'admin' },
  { to: '/admin/mybot-models', labelKey: 'nav.mybotModels', icon: <IconCpu />, adminOnly: true, section: 'admin' },
  { to: '/admin/subagents', labelKey: 'nav.subagents', icon: <IconCpu />, adminOnly: true, section: 'admin' },
  { to: '/admin/factors', labelKey: 'nav.factors', icon: <IconFactors />, adminOnly: true, section: 'admin' },
  { to: '/admin/agents-files', labelKey: 'nav.agentsFiles', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/agent-prompt-templates', labelKey: 'nav.agentPromptTemplates', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/hard-rules', labelKey: 'nav.hardRules', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/index-files', labelKey: 'nav.indexFiles', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/guides', labelKey: 'nav.guides', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/skills', labelKey: 'nav.skills', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/users', labelKey: 'nav.users', icon: <IconUsers />, adminOnly: true, section: 'admin' },
  { to: '/admin/badcases', labelKey: 'nav.badcases', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/route', labelKey: 'nav.routeAdmin', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/mybot-memo', labelKey: 'nav.mybotMemo', icon: <IconFileText />, adminOnly: true, section: 'admin' },
  { to: '/admin/settings', labelKey: 'nav.adminSettings', icon: <IconCpu />, adminOnly: true, section: 'admin' },
  { to: '/settings', labelKey: 'nav.settings', icon: <IconSettings />, section: 'notify' },
];

const BALANCE_POLL_MS = 30000;

function readStoredUser() {
  const fallback = { name: '', display_name: '', username: '', email: '' };
  try {
    const raw = localStorage.getItem('myfund_user');
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? { ...fallback, ...parsed } : fallback;
  } catch {
    return fallback;
  }
}

function mergeAndStoreUser(remoteUser) {
  const storedUser = readStoredUser();
  const nextUser = { ...storedUser, ...remoteUser };
  if (remoteUser.role !== 'admin' && remoteUser.role !== 'user') {
    nextUser.role = storedUser.role;
  }
  try {
    localStorage.setItem('myfund_user', JSON.stringify(nextUser));
  } catch {
    // 忽略本地存储错误
  }
  return nextUser;
}

function formatBalance(value, language = 'zh') {
  if (value == null || value === '') return '—';
  const number = Number(value);
  return Number.isFinite(number) ? Math.trunc(number).toLocaleString(language === 'en' ? 'en-US' : 'zh-CN') : '—';
}

function displayNameFor(user, fallback) {
  return user?.display_name || user?.name || user?.username || fallback;
}

function UserAvatar({ user, fallback = 'U', size = 'default' }) {
  const name = displayNameFor(user, fallback);
  const text = String(user?.avatar_text || name || fallback).slice(0, 2).toUpperCase();
  const imageSrc = user?.avatar_type === 'image'
    ? resolveAvatarImageSrc(user?.avatar_url, {
        fileQs: user?.avatar_file_qs,
        version: user?.avatar_updated_at,
      })
    : '';
  return imageSrc ? (
    <img
      className={`sidebar-avatar${size === 'large' ? ' large' : ''}`}
      src={imageSrc}
      alt={name}
    />
  ) : (
    <span
      className={`sidebar-avatar${size === 'large' ? ' large' : ''}`}
      style={{ background: user?.avatar_color || undefined }}
      aria-hidden="true"
    >
      {text}
    </span>
  );
}

function sessionLabel(item, untitled) {
  return (item.name || item.title || item.last_message_preview || untitled || 'Chat').trim();
}

function SessionStatusMark({ item }) {
  const { t } = useTranslation();
  const kind = sessionIndicatorKind(item);
  if (kind === 'running') {
    return (
      <span
        className="sidebar-dot is-running"
        role="status"
        aria-label={t('nav.sessionRunning')}
        title={t('nav.sessionRunning')}
      />
    );
  }
  if (kind === 'done') {
    return (
      <span
        className="sidebar-dot is-done"
        aria-label={t('nav.sessionDone')}
        title={t('nav.sessionDone')}
      >
        ✓
      </span>
    );
  }
  if (kind === 'failed') {
    return (
      <span
        className="sidebar-dot is-failed"
        aria-label={t('nav.sessionFailed')}
        title={t('nav.sessionFailed')}
      >
        ×
      </span>
    );
  }
  if (kind === 'stopped') {
    return (
      <span
        className="sidebar-dot is-stopped"
        aria-label={t('nav.sessionStopped')}
        title={t('nav.sessionStopped')}
      />
    );
  }
  return <span className={`sidebar-dot${kind === 'hollow' ? ' hollow' : ''}`} />;
}

function SessionItem({
  item,
  active,
  menuOpen,
  renaming,
  onOpen,
  onTogglePin,
  onToggleMenu,
  onRename,
  onArchive,
  onDelete,
  onOpenAutomation,
}) {
  const { t } = useTranslation();
  const untitled = t('nav.untitledSession');
  const [draft, setDraft] = useState(() => sessionLabel(item, untitled));
  const inputRef = useRef(null);

  useEffect(() => {
    if (renaming) {
      setDraft(sessionLabel(item, untitled));
      requestAnimationFrame(() => inputRef.current?.select());
    }
  }, [renaming, item, untitled]);

  const commitRename = () => {
    const next = draft.trim();
    if (next && next !== sessionLabel(item, untitled)) onRename(next);
    else onRename(null);
  };

  return (
    <div
      className={`sidebar-session${active ? ' active' : ''}${menuOpen ? ' menu-open' : ''}`}
      data-session-id={item.id}
      data-session-status={item.status || ''}
    >
      <button
        type="button"
        className="sidebar-session-main"
        onClick={() => !renaming && onOpen()}
      >
        <SessionStatusMark item={item} />
        {renaming ? (
          <input
            ref={inputRef}
            className="sidebar-session-rename"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => {
              if (e.key === 'Enter') commitRename();
              if (e.key === 'Escape') onRename(null);
            }}
            onBlur={commitRename}
          />
        ) : (
          <span className="sidebar-session-title">{sessionLabel(item, untitled)}</span>
        )}
      </button>
      <div className="sidebar-session-actions">
        {item.is_pinned && !menuOpen && (
          <span className="sidebar-session-pin-badge" aria-hidden="true">
            <IconPin filled />
          </span>
        )}
        <button
          type="button"
          className="sidebar-session-icon"
          title={item.is_pinned ? t('nav.removePin') : t('nav.pin')}
          onClick={(e) => {
            e.stopPropagation();
            onTogglePin();
          }}
        >
          <IconPin filled={item.is_pinned} />
        </button>
        <button
          type="button"
          className="sidebar-session-icon"
          title={t('nav.more')}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          onClick={(e) => {
            e.stopPropagation();
            onToggleMenu();
          }}
        >
          <IconMore />
        </button>
        {menuOpen && (
          <div className="sidebar-session-menu" role="menu">
            <button type="button" role="menuitem" onClick={() => onRename('')}>{t('nav.rename')}</button>
            <button type="button" role="menuitem" onClick={onArchive}>{t('nav.archive')}</button>
            <button type="button" role="menuitem" className="danger" onClick={onDelete}>{t('common.delete')}</button>
            {item.is_automation && (
              <button type="button" role="menuitem" onClick={onOpenAutomation}>{t('nav.openAutomation')}</button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export default function Sidebar({
  collapsed = false,
  isMobile = false,
  width,
  onToggleCollapsed,
  onRequestClose,
} = {}) {
  const { t, language, theme, setLanguage, setTheme } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const [recentOpen, setRecentOpen] = useState(true);
  const [adminOpen, setAdminOpen] = useState(() => (
    readSidebarAdminOpenPref(typeof window !== 'undefined' ? window.localStorage : undefined)
  ));
  const [sessions, setSessions] = useState([]);
  const [menuId, setMenuId] = useState(null);
  const [renameId, setRenameId] = useState(null);
  const [user, setUser] = useState(readStoredUser);
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const navRef = useRef(null);
  const profileRef = useRef(null);

  const activeSessionId = location.pathname === '/chat'
    ? Number(searchParams.get('session') || 0)
    : 0;

  // The SkillPubs introduction is static, including sidebar background reads.
  const staticHome = location.pathname === '/skillpubs' && searchParams.get('tab') !== 'tasks';

  const loadSessions = useCallback(async () => {
    if (staticHome) return;
    try {
      const data = await chatApi.listSessions();
      setSessions(Array.isArray(data) ? data : []);
    } catch {
      setSessions([]);
    }
  }, [staticHome]);

  useEffect(() => {
    if (staticHome) return undefined;
    loadSessions();
    const onChange = () => loadSessions();
    window.addEventListener(SESSIONS_CHANGED, onChange);
    window.addEventListener('focus', onChange);
    return () => {
      window.removeEventListener(SESSIONS_CHANGED, onChange);
      window.removeEventListener('focus', onChange);
    };
  }, [loadSessions, staticHome]);

  useEffect(() => {
    const onDoc = (e) => {
      if (navRef.current && !navRef.current.contains(e.target)) {
        setMenuId(null);
      }
      if (profileRef.current && !profileRef.current.contains(e.target)) {
        setProfileMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, []);

  useEffect(() => {
    let cancelled = false;
    if (staticHome || !getToken()) return undefined;

    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        setUser(mergeAndStoreUser(remoteUser));
      })
      .catch(() => {
        // 角色刷新失败时沿用本地信息；模板写操作仍由后端校验。
      });

    return () => {
      cancelled = true;
    };
  }, [staticHome]);

  useEffect(() => {
    const onUserChanged = () => {
      const cached = readCachedUser();
      if (cached && Object.keys(cached).length) {
        setUser((prev) => ({ ...prev, ...cached }));
      }
    };
    window.addEventListener(USER_CHANGED, onUserChanged);
    return () => window.removeEventListener(USER_CHANGED, onUserChanged);
  }, []);

  useEffect(() => {
    if (staticHome || !getToken()) return undefined;

    let cancelled = false;
    let intervalId;

    const refreshUser = () => {
      if (cancelled || document.hidden) return;
      userApi.me()
        .then((remoteUser) => {
          if (cancelled) return;
          setUser(mergeAndStoreUser(remoteUser));
        })
        .catch(() => {});
    };

    const startPolling = () => {
      if (cancelled || document.hidden) return;
      clearInterval(intervalId);
      intervalId = setInterval(refreshUser, BALANCE_POLL_MS);
    };

    const onVisibilityChange = () => {
      if (document.hidden) {
        clearInterval(intervalId);
        intervalId = undefined;
        return;
      }
      refreshUser();
      startPolling();
    };

    document.addEventListener('visibilitychange', onVisibilityChange);
    startPolling();

    return () => {
      cancelled = true;
      clearInterval(intervalId);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [staticHome]);

  const handleLogout = () => {
    authApi.logout();
    navigate('/login', { replace: true });
  };

  const handleNewTask = (e) => {
    e.preventDefault();
    try {
      const keys = Object.keys(sessionStorage).filter((key) => key.startsWith('myfund_chat_session'));
      keys.forEach((key) => sessionStorage.removeItem(key));
    } catch {}
    // 延迟创建：本地生成会话 uuid（URL 带上但不落库），
    // 用户发出第一条消息时后端才真正建档；没说话离开则零残留。
    let sid = '';
    try {
      if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        sid = crypto.randomUUID();
      }
    } catch {}
    if (sid) {
      navigate(`/?session=${sid}&new=1`);
    } else {
      navigate('/');
    }
    onRequestClose?.();
  };

  const displayName = displayNameFor(user, t('nav.userNotLoggedIn'));
  const navItems = NAV_ITEMS
    .filter((item) => !item.adminOnly || user.role === 'admin')
    .map((item) => ({ ...item, label: t(item.labelKey) }));
  const businessItems = navItems.filter((item) => item.section === 'business');
  const notifyItems = navItems.filter((item) => item.section === 'notify');
  const adminItems = navItems.filter((item) => item.section === 'admin');
  const pinned = sessions.filter((s) => s.is_pinned);
  const recent = sessions.filter((s) => !s.is_pinned);

  const mutate = async (id, action) => {
    try {
      await action();
      notifySessionsChanged();
      await loadSessions();
    } catch (err) {
      window.alert(err?.message || t('common.operationFailed'));
    } finally {
      setMenuId(null);
    }
  };

  const renderItem = (item) => (
    <SessionItem
      key={item.id}
      item={item}
      active={activeSessionId === item.id}
      menuOpen={menuId === item.id}
      renaming={renameId === item.id}
      onOpen={() => {
        setMenuId(null);
        navigate(`/chat?session=${item.id}`);
        onRequestClose?.();
      }}
      onTogglePin={() => mutate(item.id, () => chatApi.patchSession(item.id, { is_pinned: !item.is_pinned }))}
      onToggleMenu={() => setMenuId((cur) => (cur === item.id ? null : item.id))}
      onRename={(name) => {
        if (name === '' || name === undefined) {
          setRenameId(item.id);
          setMenuId(null);
          return;
        }
        if (name == null) {
          setRenameId(null);
          return;
        }
        setRenameId(null);
        mutate(item.id, () => chatApi.patchSession(item.id, { name }));
      }}
      onArchive={() => mutate(item.id, () => chatApi.patchSession(item.id, { is_archived: true }))}
      onDelete={() => {
        if (!window.confirm(t('nav.deleteSessionConfirm', { name: sessionLabel(item, t('nav.untitledSession')) }))) {
          setMenuId(null);
          return;
        }
        mutate(item.id, async () => {
          await chatApi.deleteSession(item.id);
          if (activeSessionId === item.id) navigate('/chat');
        });
      }}
      onOpenAutomation={() => {
        setMenuId(null);
        navigate('/automations');
        onRequestClose?.();
      }}
    />
  );

  const rail = collapsed && !isMobile;

  const toggleAdminOpen = () => {
    setAdminOpen((current) => {
      const next = !current;
      writeSidebarAdminOpenPref(
        typeof window !== 'undefined' ? window.localStorage : undefined,
        next,
      );
      return next;
    });
  };

  const renderNavLink = (item) => (
    <NavLink
      key={item.to}
      to={item.to}
      end={item.end}
      title={item.label}
      className={({ isActive }) => `sidebar-item${isActive ? ' active' : ''}`}
      onClick={item.to === '/' ? (e) => handleNewTask(e) : onRequestClose}
    >
      <span className="sidebar-item-icon">{item.icon}</span>
      <span className="sidebar-item-label">
        {item.label}
        {item.badge && <span className="sidebar-item-badge" aria-hidden="true">{item.badge}</span>}
      </span>
    </NavLink>
  );

  return (
    <aside
      className={sidebarAsideClassNames({ isMobile, collapsed })}
      style={width != null ? { width } : undefined}
    >
      <div className="sidebar-brand">
        <Link
          to="/"
          className="sidebar-logo"
          onClick={() => {
            // 点 logo = 回首页：清掉会话记忆，避免 / 恢复上次会话（列表第一个）
            try {
              Object.keys(sessionStorage)
                .filter((key) => key.startsWith('myfund_chat_session'))
                .forEach((key) => sessionStorage.removeItem(key));
            } catch {}
            onRequestClose?.();
          }}
        >
          <LogoMark />
          <span className="sidebar-logo-text">
            myfund<sup className="logo-domain">.work</sup>
          </span>
        </Link>
        <div className="sidebar-brand-actions">
          <Link to="/chat" className="sidebar-search" aria-label={t('nav.search')} title={t('nav.search')} onClick={onRequestClose}>
            <IconSearch />
          </Link>
          {onToggleCollapsed && (
            <button
              type="button"
              className="sidebar-collapse-btn"
              aria-label={rail ? t('nav.expandSidebar') : t('nav.collapseSidebar')}
              title={rail ? t('nav.expandSidebar') : t('nav.collapseSidebar')}
              onClick={onToggleCollapsed}
            >
              {rail ? '»' : '«'}
            </button>
          )}
        </div>
      </div>

      <nav className="sidebar-nav" ref={navRef}>
        {businessItems.map(renderNavLink)}
        {notifyItems.map(renderNavLink)}

        {adminItems.length > 0 && (
          <div
            className="sidebar-admin"
            data-testid="sidebar-admin-group"
            data-admin-open={adminOpen ? '1' : '0'}
          >
            <button
              type="button"
              className="sidebar-admin-toggle"
              data-testid="sidebar-admin-toggle"
              aria-expanded={adminOpen}
              aria-controls="sidebar-admin-items"
              aria-label={adminOpen ? t('nav.collapseAdmin') : t('nav.expandAdmin')}
              title={t('nav.admin')}
              onClick={toggleAdminOpen}
            >
              <span>{t('nav.admin')}</span>
              <span className={`sidebar-chevron${adminOpen ? ' open' : ''}`} aria-hidden="true">›</span>
            </button>
            {adminOpen && (
              <div id="sidebar-admin-items" className="sidebar-admin-items">
                {adminItems.map(renderNavLink)}
              </div>
            )}
          </div>
        )}

        <div className="sidebar-sessions">
          {pinned.length > 0 && (
            <div className="sidebar-session-group">
              <div className="sidebar-session-heading">{t('nav.pinned')}</div>
              {pinned.map(renderItem)}
            </div>
          )}

          <div className="sidebar-session-group sidebar-recent">
            <button
              type="button"
              className="sidebar-recent-toggle"
              onClick={() => setRecentOpen((v) => !v)}
            >
              {t('nav.recent')} <span className={`sidebar-chevron${recentOpen ? ' open' : ''}`}>›</span>
            </button>
            {recentOpen && (
              recent.length === 0 && pinned.length === 0 ? (
                <div className="sidebar-sessions-empty">{t('nav.noSessions')}</div>
              ) : (
                recent.map(renderItem)
              )
            )}
          </div>
        </div>
      </nav>

      <div className="sidebar-user" ref={profileRef}>
        <button
          type="button"
          className="sidebar-user-trigger"
          aria-haspopup="menu"
          aria-expanded={profileMenuOpen}
          aria-label={t('nav.accountMenu')}
          onClick={() => setProfileMenuOpen((open) => !open)}
        >
          <UserAvatar user={user} fallback={displayName} />
          <span className="sidebar-user-meta">
            <span className="sidebar-user-name">{displayName}</span>
            {user.email && <span className="sidebar-user-email">{user.email}</span>}
            <span className="sidebar-user-balance" title={t('nav.currentBalance')}>
              <span>{t('nav.balance')}</span>
              <strong>{formatBalance(user.balance, language)}</strong>
            </span>
          </span>
        </button>
        {profileMenuOpen && (
          <div className="sidebar-profile-menu" role="menu">
            <div className="sidebar-profile-head">
              <UserAvatar user={user} fallback={displayName} size="large" />
              <div>
                <div className="sidebar-profile-name">{displayName}</div>
                {user.email && <div className="sidebar-profile-email">{user.email}</div>}
              </div>
            </div>
            <button
              type="button"
              className="sidebar-profile-item"
              role="menuitem"
              onClick={() => {
                setProfileMenuOpen(false);
                navigate('/account');
                onRequestClose?.();
              }}
            >
              <span>{t('nav.profile')}</span>
              <span aria-hidden="true">›</span>
            </button>
            <div className="sidebar-profile-setting">
              <span>{t('nav.theme')}</span>
              <div className="sidebar-choice-group" role="group" aria-label={t('nav.theme')}>
                <button
                  type="button"
                  className={theme === 'light' ? 'active' : ''}
                  onClick={() => {
                    setTheme('light');
                    userApi.patch({ preferences: { theme: 'light' } }).catch(() => {});
                  }}
                >
                  {t('nav.lightTheme')}
                </button>
                <button
                  type="button"
                  className={theme === 'dark' ? 'active' : ''}
                  onClick={() => {
                    setTheme('dark');
                    userApi.patch({ preferences: { theme: 'dark' } }).catch(() => {});
                  }}
                >
                  {t('nav.darkTheme')}
                </button>
              </div>
            </div>
            <div className="sidebar-profile-setting">
              <span>{t('nav.language')}</span>
              <div className="sidebar-choice-group" role="group" aria-label={t('nav.language')}>
                <button
                  type="button"
                  className={language === 'zh' ? 'active' : ''}
                  onClick={() => {
                    setLanguage('zh');
                    userApi.patch({ preferences: { language: 'zh' } }).catch(() => {});
                  }}
                >
                  {t('nav.chinese')}
                </button>
                <button
                  type="button"
                  className={language === 'en' ? 'active' : ''}
                  onClick={() => {
                    setLanguage('en');
                    userApi.patch({ preferences: { language: 'en' } }).catch(() => {});
                  }}
                >
                  {t('nav.english')}
                </button>
              </div>
            </div>
            <button type="button" className="sidebar-profile-item danger" role="menuitem" onClick={handleLogout}>
              <span>{t('nav.logout')}</span>
              <span aria-hidden="true">↗</span>
            </button>
          </div>
        )}
      </div>
    </aside>
  );
}

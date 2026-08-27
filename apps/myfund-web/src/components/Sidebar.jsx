import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, NavLink, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { authApi, chatApi, notifySessionsChanged, SESSIONS_CHANGED } from '../api/client.js';
import { sidebarAsideClassNames } from '../lib/sidebarLayout.js';

function LogoMark() {
  return (
    <span className="sidebar-mark" aria-hidden="true">
      <i />
      <i />
      <i />
      <i />
    </span>
  );
}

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

function IconChat() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M2.5 4.2A1.7 1.7 0 014.2 2.5h7.6A1.7 1.7 0 0113.5 4.2v4.6a1.7 1.7 0 01-1.7 1.7H6.2L2.5 13.2V4.2z" strokeLinejoin="round" />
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
  { to: '/', label: '新任务', icon: <IconPen />, end: true },
  { to: '/watchlist', label: '自选股', icon: <IconList /> },
  { to: '/automations', label: '自动化', icon: <IconClock /> },
  { to: '/artifacts', label: '产物', icon: <IconLibrary /> },
  { to: '/settings', label: '消息通知', icon: <IconChat /> },
];

function sessionLabel(item) {
  return (item.name || item.title || item.last_message_preview || '新会话').trim();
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
  const [draft, setDraft] = useState(sessionLabel(item));
  const inputRef = useRef(null);

  useEffect(() => {
    if (renaming) {
      setDraft(sessionLabel(item));
      requestAnimationFrame(() => inputRef.current?.select());
    }
  }, [renaming, item]);

  const commitRename = () => {
    const next = draft.trim();
    if (next && next !== sessionLabel(item)) onRename(next);
    else onRename(null);
  };

  return (
    <div className={`sidebar-session${active ? ' active' : ''}${menuOpen ? ' menu-open' : ''}`}>
      <button
        type="button"
        className="sidebar-session-main"
        onClick={() => !renaming && onOpen()}
      >
        <span className={`sidebar-dot${item.is_automation ? ' hollow' : ''}`} />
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
          <span className="sidebar-session-title">{sessionLabel(item)}</span>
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
          title={item.is_pinned ? '取消置顶' : '置顶'}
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
          title="更多"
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
            <button type="button" role="menuitem" onClick={() => onRename('')}>重命名</button>
            <button type="button" role="menuitem" onClick={onArchive}>归档</button>
            <button type="button" role="menuitem" className="danger" onClick={onDelete}>删除</button>
            {item.is_automation && (
              <button type="button" role="menuitem" onClick={onOpenAutomation}>打开自动化</button>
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
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const [recentOpen, setRecentOpen] = useState(true);
  const [sessions, setSessions] = useState([]);
  const [menuId, setMenuId] = useState(null);
  const [renameId, setRenameId] = useState(null);
  const [buildId, setBuildId] = useState(null);
  const navRef = useRef(null);

  const activeSessionId = location.pathname === '/chat'
    ? Number(searchParams.get('session') || 0)
    : 0;

  const loadSessions = useCallback(async () => {
    try {
      const data = await chatApi.listSessions();
      setSessions(Array.isArray(data) ? data : []);
    } catch {
      setSessions([]);
    }
  }, []);

  useEffect(() => {
    loadSessions();
    const onChange = () => loadSessions();
    window.addEventListener(SESSIONS_CHANGED, onChange);
    window.addEventListener('focus', onChange);
    return () => {
      window.removeEventListener(SESSIONS_CHANGED, onChange);
      window.removeEventListener('focus', onChange);
    };
  }, [loadSessions]);

  useEffect(() => {
    const onDoc = (e) => {
      if (navRef.current && !navRef.current.contains(e.target)) {
        setMenuId(null);
      }
    };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, []);

  useEffect(() => {
    fetch('/api/health')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => setBuildId(d?.frontend_build || null))
      .catch(() => {});
  }, []);

  let user = { name: '未登录', email: '' };
  try {
    const raw = localStorage.getItem('myfund_user');
    if (raw) user = { name: '未登录', email: '', ...JSON.parse(raw) };
  } catch {
    // 忽略解析错误
  }

  const handleLogout = () => {
    authApi.logout();
    navigate('/login', { replace: true });
  };

  const initials = (user.name || 'U').slice(0, 2).toUpperCase();
  const pinned = sessions.filter((s) => s.is_pinned);
  const recent = sessions.filter((s) => !s.is_pinned);

  const mutate = async (id, action) => {
    try {
      await action();
      notifySessionsChanged();
      await loadSessions();
    } catch (err) {
      window.alert(err?.message || '操作失败');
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
        if (!window.confirm(`删除会话「${sessionLabel(item)}」？此操作不可恢复。`)) {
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

  return (
    <aside
      className={sidebarAsideClassNames({ isMobile, collapsed })}
      style={width != null ? { width } : undefined}
    >
      <div className="sidebar-brand">
        <Link to="/" className="sidebar-logo" onClick={onRequestClose}>
          <LogoMark />
          <span className="sidebar-logo-text">myfund</span>
        </Link>
        <div className="sidebar-brand-actions">
          <Link to="/chat" className="sidebar-search" aria-label="打开对话" title="打开对话" onClick={onRequestClose}>
            <IconSearch />
          </Link>
          {onToggleCollapsed && (
            <button
              type="button"
              className="sidebar-collapse-btn"
              aria-label={rail ? '展开侧栏' : '收起侧栏'}
              title={rail ? '展开侧栏' : '收起侧栏'}
              onClick={onToggleCollapsed}
            >
              {rail ? '»' : '«'}
            </button>
          )}
        </div>
      </div>

      <nav className="sidebar-nav" ref={navRef}>
        {NAV_ITEMS.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            title={item.label}
            className={({ isActive }) => `sidebar-item${isActive ? ' active' : ''}`}
            onClick={onRequestClose}
          >
            <span className="sidebar-item-icon">{item.icon}</span>
            <span>{item.label}</span>
          </NavLink>
        ))}

        <div className="sidebar-sessions">
          {pinned.length > 0 && (
            <div className="sidebar-session-group">
              <div className="sidebar-session-heading">置顶</div>
              {pinned.map(renderItem)}
            </div>
          )}

          <div className="sidebar-session-group sidebar-recent">
            <button
              type="button"
              className="sidebar-recent-toggle"
              onClick={() => setRecentOpen((v) => !v)}
            >
              最近 <span className={`sidebar-chevron${recentOpen ? ' open' : ''}`}>›</span>
            </button>
            {recentOpen && (
              recent.length === 0 && pinned.length === 0 ? (
                <div className="sidebar-sessions-empty">暂无会话</div>
              ) : (
                recent.map(renderItem)
              )
            )}
          </div>
        </div>
      </nav>

      <div className="sidebar-user">
        <div className="sidebar-avatar">{initials}</div>
        <div className="sidebar-user-meta">
          <div className="sidebar-user-name">{user.name}</div>
          {user.email && <div className="sidebar-user-email">{user.email}</div>}
        </div>
        <button className="sidebar-logout" onClick={handleLogout} title="退出登录">
          ×
        </button>
      </div>
      <div className="sidebar-build" title="前端构建版本">{buildId ? `v-${buildId}` : ''}</div>
    </aside>
  );
}

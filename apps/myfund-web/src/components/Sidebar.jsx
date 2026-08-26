import { NavLink, useNavigate } from 'react-router-dom';
import { authApi } from '../api/client.js';

function StarIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M8 1.5l1.9 3.9 4.3.6-3.1 3 .7 4.3L8 11.3l-3.8 2 .7-4.3-3.1-3 4.3-.6L8 1.5z" strokeLinejoin="round" />
    </svg>
  );
}

function ChatIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M1.5 4a2 2 0 012-2h9a2 2 0 012 2v5a2 2 0 01-2 2H6l-3.5 3V11a2 2 0 01-1-1.7V4z" strokeLinejoin="round" />
    </svg>
  );
}

function ZapIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M9 1.5L3 9h3.5L6.5 14.5 13 6.5H9L9 1.5z" strokeLinejoin="round" />
    </svg>
  );
}

function BellIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
      <path d="M8 2a4.5 4.5 0 00-4.5 4.5c0 2.5-1 3.5-1 3.5h11s-1-1-1-3.5A4.5 4.5 0 008 2z" strokeLinejoin="round" />
      <path d="M6.5 13a1.6 1.6 0 003 0" strokeLinecap="round" />
    </svg>
  );
}

const NAV_ITEMS = [
  { to: '/', label: '自选', icon: <StarIcon />, end: true },
  { to: '/chat', label: '诊断', icon: <ChatIcon /> },
  { to: '/automations', label: '自动化', icon: <ZapIcon /> },
  { to: '/settings', label: '消息渠道', icon: <BellIcon /> },
];

export default function Sidebar() {
  const navigate = useNavigate();

  let user = { name: '未登录', email: '' };
  try {
    const raw = localStorage.getItem('myfund_user');
    if (raw) user = { name: '未登录', email: '', ...JSON.parse(raw) };
  } catch {
    // 忽略解析错误，使用默认值
  }

  const handleLogout = () => {
    // 后端无 /auth/logout 端点：本地清理 myfund_*（token/用户信息）后跳登录页
    authApi.logout();
    navigate('/login', { replace: true });
  };

  const initials = (user.name || 'U').slice(0, 1).toUpperCase();

  return (
    <aside className="sidebar">
      <nav className="sidebar-nav">
        {NAV_ITEMS.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            className={({ isActive }) => `sidebar-item${isActive ? ' active' : ''}`}
          >
            <span className="sidebar-item-icon">{item.icon}</span>
            <span>{item.label}</span>
          </NavLink>
        ))}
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
    </aside>
  );
}

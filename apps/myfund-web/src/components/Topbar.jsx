import { Link } from 'react-router-dom';

export default function Topbar() {
  return (
    <header className="topbar">
      <Link to="/" className="topbar-logo">
        myfund
      </Link>

      <div className="topbar-search">
        <span className="topbar-search-icon">+</span>
        <input
          className="topbar-search-input"
          placeholder="问问股票、趋势或异动…"
          aria-label="搜索"
        />
      </div>

      <span className="topbar-badge">myfund Pro</span>
    </header>
  );
}

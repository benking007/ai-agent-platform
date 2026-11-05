import { useEffect, useState } from 'react';
import { Link, NavLink, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { request } from './api.js';
import { Icon } from './components.jsx';
import Home from './Home.jsx';
import Docs from './Docs.jsx';
import Console, { SignIn } from './Console.jsx';
import TryIt from './TryIt.jsx';

export default function App() {
  const [operations, setOperations] = useState([]);
  const [spec, setSpec] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [session, setSession] = useState(null);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [sessionError, setSessionError] = useState(null);
  const [memoryKey, setMemoryKey] = useState('');
  const [menu, setMenu] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  async function load() {
    setLoading(true);
    setError(null);
    try {
      const [catalog, contract] = await Promise.all([
        request('/catalog'),
        request('/openapi.json'),
      ]);
      setOperations(catalog.operations || []);
      setSpec(contract);
    } catch (failure) {
      setError(failure);
    } finally {
      setLoading(false);
    }
  }
  async function refreshSession() {
    setSessionLoading(true);
    setSessionError(null);
    try {
      setSession(await request('/console-api/session'));
    } catch (failure) {
      setSession(null);
      if (failure.status !== 401) setSessionError(failure);
    } finally {
      setSessionLoading(false);
    }
  }
  async function logout() {
    try {
      await request('/console-api/logout', { method: 'POST', csrf: session?.csrf_token });
      setMemoryKey('');
      setSession(null);
      navigate('/');
    } catch (failure) {
      setSessionError(failure);
    }
  }
  useEffect(() => {
    void load();
    void refreshSession();
  }, []);
  useEffect(() => {
    setMenu(false);
    window.scrollTo(0, 0);
  }, [location.pathname]);
  const shared = { operations, spec, loading, error, retry: load };
  return (
    <>
      <a className="skip-link" href="#content">
        跳到主要内容
      </a>
      <header className="site-header">
        <div className="header-inner">
          <Link className="brand" to="/" aria-label="Invstbot 数据开放平台首页">
            <span className="brand-mark">
              <i />
              <i />
              <i />
            </span>
            invstbot<span className="brand-label">Data API</span>
          </Link>
          <button
            className="icon-button mobile-menu"
            aria-label="导航菜单"
            aria-expanded={menu}
            onClick={() => setMenu(!menu)}
          >
            <Icon type="menu" />
          </button>
          <nav className={menu ? 'is-open' : ''} aria-label="主导航">
            <NavLink to="/" end>
              首页
            </NavLink>
            <NavLink to="/docs">接口文档</NavLink>
            <NavLink to="/try">在线试调</NavLink>
            <NavLink to="/console/usage">用量</NavLink>
          </nav>
          <Link className="button small header-console" to="/console/keys">
            {session ? '开发者控制台' : '登录 / 控制台'}
            <Icon />
          </Link>
        </div>
      </header>
      <div
        id="content"
        className={`page-wrap ${location.pathname.startsWith('/docs') || location.pathname.startsWith('/console') ? 'with-sidebar' : ''}`}
      >
        <Routes>
          <Route path="/" element={<Home {...shared} />} />
          <Route path="/docs" element={<Docs {...shared} />} />
          <Route path="/docs/:category/:op" element={<Docs {...shared} />} />
          <Route
            path="/try"
            element={<TryIt {...shared} memoryKey={memoryKey} setMemoryKey={setMemoryKey} />}
          />
          <Route path="/login" element={<SignIn />} />
          <Route
            path="/console/*"
            element={
              <Console
                session={session}
                sessionLoading={sessionLoading}
                sessionError={sessionError}
                refreshSession={refreshSession}
                onLogout={logout}
                onKey={(key) => {
                  setMemoryKey(key);
                  navigate('/try');
                }}
              />
            }
          />
          <Route
            path="*"
            element={
              <div className="empty">
                <h1>页面未找到</h1>
                <Link to="/docs">浏览接口文档</Link>
              </div>
            }
          />
        </Routes>
      </div>
      <footer className="site-footer">
        <span>© {new Date().getFullYear()} Invstbot · 金融数据开放平台</span>
        <a href="/openapi.json">OpenAPI</a>
        <span>数据仅供研究参考</span>
      </footer>
    </>
  );
}

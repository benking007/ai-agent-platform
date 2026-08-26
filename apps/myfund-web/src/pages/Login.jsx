import { useState } from 'react';
import { useNavigate, useLocation, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import { authApi, setToken } from '../api/client.js';

export default function Login() {
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const from = location.state?.from?.pathname || '/';

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError('请输入用户名和密码');
      return;
    }
    setError('');
    setLoading(true);
    try {
      const data = await authApi.login({ username: username.trim(), password });
      const token = data?.token || data?.access_token || data?.jwt;
      if (!token) {
        throw new Error('登录响应中缺少 token');
      }
      setToken(token);
      localStorage.setItem('myfund_user', JSON.stringify({ name: username.trim() }));
      navigate(from, { replace: true });
    } catch (err) {
      setError(err.message || '登录失败，请重试');
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthCard title="登录" subtitle="欢迎回到 myfund">
      {error && <div className="auth-error">{error}</div>}

      <form onSubmit={handleSubmit}>
        <div className="auth-field">
          <label className="field-label" htmlFor="login-username">
            用户名
          </label>
          <input
            id="login-username"
            className="input"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            placeholder="用户名或邮箱"
          />
        </div>

        <div className="auth-field">
          <label className="field-label" htmlFor="login-password">
            密码
          </label>
          <input
            id="login-password"
            className="input"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            placeholder="密码"
          />
        </div>

        <button className="btn-primary auth-submit" type="submit" disabled={loading}>
          {loading ? '登录中…' : '登录'}
        </button>
      </form>

      <div className="auth-divider">或</div>

      <button
        className="btn-google"
        type="button"
        onClick={() => {
          window.location.href = authApi.oauthGoogleUrl();
        }}
      >
        <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
          <path
            fill="#EA4335"
            d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"
          />
          <path
            fill="#4285F4"
            d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"
          />
          <path
            fill="#FBBC05"
            d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"
          />
          <path
            fill="#34A853"
            d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"
          />
        </svg>
        使用 Google 登录
      </button>

      <div className="auth-footer">
        还没有账号？<Link to="/register">立即注册</Link>
      </div>
    </AuthCard>
  );
}

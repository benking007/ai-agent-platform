import { useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import { authApi } from '../api/client.js';

export default function Register() {
  const navigate = useNavigate();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError('请填写用户名和密码');
      return;
    }
    if (username.trim().length < 2) {
      setError('用户名至少 2 位');
      return;
    }
    if (password.length < 6) {
      setError('密码至少 6 位');
      return;
    }
    if (password !== confirm) {
      setError('两次输入的密码不一致');
      return;
    }
    setError('');
    setLoading(true);
    try {
      // 后端 RegisterIn 仅接收 username/password（无 email 字段）
      await authApi.register({ username: username.trim(), password });
      navigate('/login', { replace: true });
    } catch (err) {
      setError(err.message || '注册失败，请重试');
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthCard title="注册" subtitle="创建你的 myfund 账号">
      {error && <div className="auth-error">{error}</div>}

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

      <div className="auth-divider">或使用用户名注册</div>

      <form onSubmit={handleSubmit}>
        <div className="auth-field">
          <label className="field-label" htmlFor="reg-username">
            用户名
          </label>
          <input
            id="reg-username"
            className="input"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            placeholder="用户名"
          />
        </div>

        <div className="auth-field">
          <label className="field-label" htmlFor="reg-password">
            密码
          </label>
          <input
            id="reg-password"
            className="input"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            placeholder="至少 6 位"
          />
        </div>

        <div className="auth-field">
          <label className="field-label" htmlFor="reg-confirm">
            确认密码
          </label>
          <input
            id="reg-confirm"
            className="input"
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password"
            placeholder="再次输入密码"
          />
        </div>

        <button className="btn-primary auth-submit" type="submit" disabled={loading}>
          {loading ? '注册中…' : '注册'}
        </button>
      </form>

      <div className="auth-footer">
        已有账号？<Link to="/login">直接登录</Link>
      </div>
    </AuthCard>
  );
}

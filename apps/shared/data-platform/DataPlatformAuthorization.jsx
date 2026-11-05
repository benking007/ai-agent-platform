import { useEffect, useRef, useState } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { clearAuthorizationReturn, saveAuthorizationReturn } from './authorization.js';
import './authorization.css';

export default function DataPlatformAuthorization({ signedIn, authorize }) {
  const location = useLocation();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);
  useEffect(() => {
    if (signedIn) clearAuthorizationReturn();
    else saveAuthorizationReturn(location.pathname + location.search);
  }, [signedIn, location.pathname, location.search]);

  if (!signedIn) return <Navigate to="/login" replace state={{ from: location }} />;

  async function submit(event) {
    event.preventDefault();
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setError('');
    try {
      const query = new URLSearchParams(location.search);
      const fields = ['client_id', 'redirect_uri', 'state', 'code_challenge', 'code_challenge_method'];
      const body = Object.fromEntries(fields.map((field) => [field, query.get(field) || '']));
      const result = await authorize(body);
      const expected = new URL(body.redirect_uri);
      const target = new URL(result.redirect_url);
      if (target.origin !== expected.origin || target.pathname !== expected.pathname || !target.searchParams.get('code')) throw new Error('登录请求无效，请从开放平台重新进入。');
      window.location.assign(target.href);
    } catch (failure) {
      setError(failure.message || '暂时无法完成授权，请稍后重试。');
      locked.current = false;
      setBusy(false);
    }
  }

  return <main className="data-platform-authorization"><form onSubmit={submit}>
    <p className="data-platform-authorization-brand">Invstbot 数据开放平台</p>
    <h1>使用当前账号继续</h1>
    <p>开放平台将使用你的账号名称和邮箱，供你管理 API Key 与查询调用用量。</p>
    {error ? <p role="alert">{error}</p> : null}
    <button type="submit" disabled={busy}>{busy ? '正在连接…' : '同意并继续'}</button>
    <a href="/">返回首页</a>
  </form></main>;
}

import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { authApi, persistAuthSession } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

/**
 * Google 绑定页：Google 邮箱已被注册（如 benking 已绑定 ben.wangzj@gmail.com），
 * 用户需输入该账号的密码验证，验证通过后把 Google 账号绑定到该 myfund 账号。
 */
export default function GoogleBind() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const email = params.get('email') || '';
  const bindToken = params.get('token') || '';
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    setError('');
    if (!password) {
      setError(t('auth.passwordRequired'));
      return;
    }
    setLoading(true);
    try {
      const data = await authApi.googleBind({ bind_token: bindToken, password });
      if (data?.desktop_complete === true) {
        navigate('/oauth/google/desktop/complete?result=complete', { replace: true });
        return;
      }
      const token = persistAuthSession(data, data.username || '');
      if (!token) throw new Error(t('auth.loginResponseMissingToken'));
      navigate('/', { replace: true });
    } catch (err) {
      setError(err.status === 401 ? t('auth.bindPasswordWrong') : (err.status === 400 ? t('auth.bindTokenExpired') : (err.message || t('common.operationFailed'))));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-logo">
          <span className="auth-logo-text">
            myfund<sup className="logo-domain">.work</sup>
          </span>
        </div>
        <h1 className="auth-title">{t('auth.bindAccount')}</h1>
        <p className="auth-subtitle">{t('auth.bindSubtitle')}</p>
        <p className="auth-bind-email">{email}</p>
        {error && <div className="auth-error" role="alert">{error}</div>}
        <form onSubmit={submit}>
          <div className="auth-field">
            <label className="field-label" htmlFor="bind-password">{t('auth.bindPasswordLabel')}</label>
            <input
              id="bind-password"
              className="input"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder={t('auth.bindPasswordPlaceholder')}
            />
          </div>
          <button type="submit" className="btn-primary auth-submit" disabled={loading || !bindToken}>
            {loading ? t('common.saving') : t('auth.bindConfirm')}
          </button>
        </form>
        <div className="auth-alt-actions">
          <button type="button" className="auth-link" onClick={() => navigate('/login', { replace: true })}>
            {t('auth.backToLogin')}
          </button>
        </div>
      </div>
    </div>
  );
}

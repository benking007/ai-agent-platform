import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { authApi, persistAuthSession } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

/**
 * Google OAuth 回调页：用后端一次性 code 换 JWT，写入登录态后跳转首页。
 */
export default function OAuthCallback() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const handled = useRef(false);
  const [state, setState] = useState('processing'); // processing | success | error

  useEffect(() => {
    if (handled.current) return;
    handled.current = true;

    const code = params.get('code');
    const legacyToken = params.get('token');
    const apply = (payload) => {
      const token = payload?.token;
      if (!token) {
        setState('error');
        return;
      }
      persistAuthSession(
        {
          token,
          username: payload.username || '',
          id: payload.id,
          balance: payload.balance,
        },
        payload.username || '',
      );
      setState('success');
      navigate('/', { replace: true });
    };

    if (code) {
      authApi.googleExchange({ code }).then(apply).catch(() => setState('error'));
      return;
    }
    if (legacyToken) {
      apply({
        token: legacyToken,
        username: params.get('username') || '',
        id: params.get('id') ? Number(params.get('id')) : undefined,
        balance: params.get('balance') ? Number(params.get('balance')) : undefined,
      });
      return;
    }
    setState('error');
  }, [params, navigate]);

  if (state === 'error') {
    return (
      <div className="auth-page">
        <div className="auth-card">
          <div className="auth-logo">
            <span className="auth-logo-text">
              myfund<sup className="logo-domain">.work</sup>
            </span>
          </div>
          <h1 className="auth-title">{t('auth.login')}</h1>
          <p className="auth-error">{t('auth.oauthCallbackMissingToken')}</p>
          <button
            type="button"
            className="btn-primary auth-submit"
            onClick={() => navigate('/login', { replace: true })}
          >
            {t('auth.backToLogin')}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-logo">
          <span className="auth-logo-text">
            myfund<sup className="logo-domain">.work</sup>
          </span>
        </div>
        <p className="auth-subtitle">{t('auth.oauthCallbackProcessing')}</p>
      </div>
    </div>
  );
}

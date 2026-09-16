import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { authApi, persistAuthSession, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

/**
 * Google OAuth 回调页：用后端一次性 code 换 JWT，写入登录态后跳转首页。
 *
 * 只接受 `?code=`。早期的 `?token=&username=&id=` 直落登录态分支已删除：
 * 攻击者可用自己的 JWT 拼一个链接诱导受害者点开，受害者会无提示地进入
 * 攻击者的账号（登录 CSRF / 会话固定），后续上传的持仓、API key 全部落到
 * 对方可读的账号里。身份信息一律以 /api/user/me 返回为准，不信 URL 参数。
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
    if (!code) {
      setState('error');
      return;
    }
    authApi
      .googleExchange({ code })
      .then(async (payload) => {
        const token = persistAuthSession(payload, payload?.username || '');
        if (!token) {
          setState('error');
          return;
        }
        try {
          await userApi.me();
        } catch {
          // 拿不到资料不阻断登录；后续页面会再拉 /user/me。
        }
        setState('success');
        navigate('/', { replace: true });
      })
      .catch(() => setState('error'));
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

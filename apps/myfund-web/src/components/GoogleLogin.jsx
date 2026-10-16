import { useEffect, useRef, useState } from 'react';
import { authApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

function GoogleIcon() {
  return <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
    <path fill="#4285F4" d="M43.61 24.46c0-1.36-.12-2.66-.35-3.92H24v7.43h11a9.4 9.4 0 0 1-4.08 6.17v5.13h6.61c3.87-3.56 6.08-8.81 6.08-14.81Z" />
    <path fill="#34A853" d="M24 44c5.51 0 10.13-1.83 13.53-4.73l-6.61-5.13c-1.83 1.23-4.17 1.97-6.92 1.97-5.33 0-9.84-3.6-11.45-8.44H5.73v5.3A20 20 0 0 0 24 44Z" />
    <path fill="#FBBC05" d="M12.55 27.67a12 12 0 0 1 0-7.34v-5.3H5.73a20 20 0 0 0 0 17.94l6.82-5.3Z" />
    <path fill="#EA4335" d="M24 11.89c3 0 5.69 1.03 7.8 3.04l5.85-5.85A19.57 19.57 0 0 0 24 4 20 20 0 0 0 5.73 15.03l6.82 5.3c1.61-4.84 6.12-8.44 11.45-8.44Z" />
  </svg>;
}

// Web 与桌面共用的 Google 登录入口：有 window.myfundDesktop 时在系统浏览器授权并轮询结果，
// 否则整页跳转到后端 /api/auth/oauth/google，回到 /oauth/google/callback 用一次性 code 换会话。
export default function GoogleLogin({ onSuccess, onBusy, disabled = false, desktopAuth }) {
  const { language, t } = useTranslation();
  const en = language === 'en';
  const bridge = desktopAuth || window.myfundDesktop;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const mounted = useRef(false), pending = useRef(false);
  useEffect(() => { mounted.current = true; return () => {
    mounted.current = false;
    if (pending.current) void bridge?.cancelGoogleLogin?.().catch(() => {});
  }; }, [bridge]);
  if (!bridge) {
    // 不保留 busy：从 Google 页返回时页面可能由 bfcache 恢复，按钮必须仍可点击。
    const openWeb = () => { if (!disabled) window.location.assign(authApi.oauthGoogleUrl()); };
    return <div className="google-login">
      <div className="auth-divider">{t('auth.or')}</div>
      <button type="button" className="btn-google" onClick={openWeb} disabled={disabled}>
        <GoogleIcon />
        {t('auth.googleLogin')}
      </button>
    </div>;
  }
  const open = async () => {
    if (pending.current || disabled) return;
    pending.current = true; setBusy(true); setError(''); onBusy?.(true);
    try {
      const result = await bridge.loginGoogle();
      if (mounted.current) onSuccess(result);
    } catch (err) { if (mounted.current) setError(err.message || (en ? 'Google sign-in failed. Please retry.' : 'Google 登录失败，请重试。')); }
    finally { pending.current = false; if (mounted.current) { setBusy(false); onBusy?.(false); } }
  };
  return <div className="google-login">
    <div className="auth-divider">{t('auth.or')}</div>
    <button type="button" className="btn-google" onClick={open} disabled={busy || disabled}>
      <GoogleIcon />
      {busy ? (en ? 'Waiting for browser sign-in…' : '等待浏览器登录…') : t('auth.googleLogin')}
      {!busy && <span aria-hidden="true">↗</span>}
    </button>
    {busy && <>
      <p role="status" className="account-help-text">{en ? 'Continue in your system browser. The app will sign in automatically when finished.' : '请在系统浏览器完成 Google 授权，完成后客户端会自动登录。'}</p>
      <div className="auth-alt-actions">
        <button type="button" className="auth-link" onClick={() => bridge.reopenGoogleLogin().catch(err => { if (mounted.current) setError(err.message); })}>{en ? 'Reopen browser' : '重新打开浏览器'}</button>
        <button type="button" className="auth-link" onClick={() => bridge.cancelGoogleLogin().catch(err => { if (mounted.current) setError(err.message); })}>{en ? 'Cancel' : '取消登录'}</button>
      </div>
    </>}
    {error && <p role="alert" className="auth-error">{error}</p>}
  </div>;
}

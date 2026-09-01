import { useRef, useState } from 'react';
import { useNavigate, useLocation, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import CaptchaField from '../components/CaptchaField.jsx';
import { authApi, persistAuthSession } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function Login() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const captchaRef = useRef(null);
  const [tab, setTab] = useState('password');
  const [emailOrUsername, setEmailOrUsername] = useState('');
  const [password, setPassword] = useState('');
  const [email, setEmail] = useState('');
  const [captchaText, setCaptchaText] = useState('');
  const [captchaId, setCaptchaId] = useState('');
  const [code, setCode] = useState('');
  const [codeSent, setCodeSent] = useState(false);
  const [error, setError] = useState('');
  const expired = new URLSearchParams(location.search).get('expired') === '1';
  const [info, setInfo] = useState(
    location.state?.resetSuccess
      ? t('auth.resetSuccess')
      : (expired ? t('auth.sessionExpired') : ''),
  );
  const [loading, setLoading] = useState(false);

  const from = location.state?.from?.pathname || '/';

  const finishLogin = (data, fallbackName) => {
    const token = persistAuthSession(data, fallbackName);
    if (!token) {
      throw new Error(t('auth.loginResponseMissingToken'));
    }
    navigate(from, { replace: true });
  };

  const refreshCaptcha = () => {
    captchaRef.current?.refresh();
  };

  const handlePasswordSubmit = async (e) => {
    e.preventDefault();
    if (!emailOrUsername.trim() || !password) {
      setError(t('auth.enterCredentials'));
      return;
    }
    if (!captchaText.trim()) {
      setError(t('auth.captchaRequired'));
      return;
    }
    setError('');
    setInfo('');
    setLoading(true);
    try {
      const data = await authApi.login({
        email_or_username: emailOrUsername.trim(),
        password,
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      });
      finishLogin(data, emailOrUsername.trim());
    } catch (err) {
      setError(err.message || t('auth.loginFailed'));
    } finally {
      setLoading(false);
      refreshCaptcha();
    }
  };

  const handleSendLoginCode = async (e) => {
    e.preventDefault();
    if (!email.trim()) {
      setError(t('auth.enterEmail'));
      return;
    }
    if (!EMAIL_RE.test(email.trim())) {
      setError(t('auth.invalidEmail'));
      return;
    }
    if (!captchaText.trim()) {
      setError(t('auth.captchaRequired'));
      return;
    }
    setError('');
    setInfo('');
    setLoading(true);
    try {
      await authApi.loginCode({
        email: email.trim(),
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      });
      setCodeSent(true);
      setInfo(t('auth.codeSent'));
    } catch (err) {
      setError(err.message || t('auth.loginFailed'));
    } finally {
      setLoading(false);
      refreshCaptcha();
    }
  };

  const handleCodeLogin = async (e) => {
    e.preventDefault();
    if (!email.trim()) {
      setError(t('auth.enterEmail'));
      return;
    }
    if (!/^\d{8}$/.test(code.trim())) {
      setError(t('auth.emailCodeInvalid'));
      return;
    }
    setError('');
    setInfo('');
    setLoading(true);
    try {
      const data = await authApi.loginCodeVerify({
        email: email.trim(),
        code: code.trim(),
      });
      finishLogin(data, email.trim());
    } catch (err) {
      setError(err.message || t('auth.loginFailed'));
    } finally {
      setLoading(false);
    }
  };

  const switchTab = (next) => {
    setTab(next);
    setError('');
    setInfo('');
    setCode('');
    setCodeSent(false);
    setCaptchaText('');
  };

  return (
    <AuthCard title={t('auth.login')} subtitle={t('auth.welcomeBack')}>
      <div className="auth-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'password'}
          className={`auth-tab${tab === 'password' ? ' active' : ''}`}
          onClick={() => switchTab('password')}
        >
          {t('auth.passwordLogin')}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'code'}
          className={`auth-tab${tab === 'code' ? ' active' : ''}`}
          onClick={() => switchTab('code')}
        >
          {t('auth.codeLogin')}
        </button>
      </div>

      {error && <div className="auth-error">{error}</div>}
      {info && !error && <div className="auth-success">{info}</div>}

      {tab === 'password' ? (
        <form onSubmit={handlePasswordSubmit}>
          <div className="auth-field">
            <label className="field-label" htmlFor="login-account">
              {t('auth.usernameOrEmail')}
            </label>
            <input
              id="login-account"
              className="input"
              value={emailOrUsername}
              onChange={(e) => setEmailOrUsername(e.target.value)}
              autoComplete="username"
              placeholder={t('auth.emailPlaceholder')}
            />
          </div>

          <div className="auth-field">
            <label className="field-label" htmlFor="login-password">
              {t('auth.password')}
            </label>
            <input
              id="login-password"
              className="input"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              placeholder={t('auth.password')}
            />
          </div>

          <CaptchaField
            ref={captchaRef}
            id="login-captcha"
            value={captchaText}
            onChange={setCaptchaText}
            onRefresh={setCaptchaId}
          />

          <div className="auth-forgot">
            <Link className="auth-link" to="/forgot">{t('auth.forgotPassword')}</Link>
          </div>

          <button className="btn-primary auth-submit" type="submit" disabled={loading}>
            {loading ? t('auth.loggingIn') : t('auth.login')}
          </button>
        </form>
      ) : (
        <form onSubmit={codeSent ? handleCodeLogin : handleSendLoginCode}>
          <div className="auth-field">
            <label className="field-label" htmlFor="login-email">
              {t('auth.email')}
            </label>
            <input
              id="login-email"
              className="input"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="email"
              placeholder={t('auth.emailPlaceholder')}
            />
          </div>

          {!codeSent && (
            <CaptchaField
              ref={captchaRef}
              id="login-code-captcha"
              value={captchaText}
              onChange={setCaptchaText}
              onRefresh={setCaptchaId}
            />
          )}

          {codeSent && (
            <div className="auth-field">
              <label className="field-label" htmlFor="login-email-code">
                {t('auth.emailCode')}
              </label>
              <input
                id="login-email-code"
                className="input"
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={8}
                placeholder={t('auth.emailCodePlaceholder')}
              />
            </div>
          )}

          <button className="btn-primary auth-submit" type="submit" disabled={loading}>
            {loading
              ? (codeSent ? t('auth.loggingIn') : t('auth.sendingCode'))
              : (codeSent ? t('auth.login') : t('auth.sendCode'))}
          </button>

          {codeSent && (
            <button
              type="button"
              className="auth-link auth-resend"
              onClick={() => {
                setCodeSent(false);
                setCode('');
                setInfo('');
                setError('');
              }}
            >
              {t('auth.resendCode')}
            </button>
          )}
        </form>
      )}

      <div className="auth-divider">{t('auth.or')}</div>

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
        {t('auth.googleLogin')}
      </button>

      <div className="auth-footer">
        {t('auth.noAccount')}<Link to="/register">{t('auth.signUpNow')}</Link>
      </div>
    </AuthCard>
  );
}

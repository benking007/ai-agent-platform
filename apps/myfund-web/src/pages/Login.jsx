import { useRef, useState } from 'react';
import { useNavigate, useLocation, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import CaptchaField from '../components/CaptchaField.jsx';
import GoogleLogin from '../components/GoogleLogin.jsx';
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
  const [googleBusy, setGoogleBusy] = useState(false);

  const from = location.state?.from?.pathname
    ? location.state.from.pathname + (location.state.from.search || '') : '/';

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
      setInfo(t('auth.loginCodeSent'));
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
        <form onSubmit={handlePasswordSubmit}><fieldset disabled={googleBusy} style={{ border: 0, padding: 0, margin: 0 }}>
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
        </fieldset></form>
      ) : (
        <form onSubmit={codeSent ? handleCodeLogin : handleSendLoginCode}><fieldset disabled={googleBusy} style={{ border: 0, padding: 0, margin: 0 }}>
          <p className="auth-hint">{t('auth.loginCodeNewAccount')}</p>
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
        </fieldset></form>
      )}

      <GoogleLogin disabled={loading} onBusy={setGoogleBusy} onSuccess={data => finishLogin(data, data?.username || '')} />
      <div className="auth-footer">
        {t('auth.noAccount')}<Link to="/register">{t('auth.signUpNow')}</Link>
      </div>
    </AuthCard>
  );
}

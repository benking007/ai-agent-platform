import ErrorNotice from '../components/ErrorNotice.jsx';
import { useRef, useState } from 'react';
import { authApi, setToken } from '../api.js';
import CaptchaField from '../components/CaptchaField.jsx';
import { usePreferences } from '../components/PreferencesProvider.jsx';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function Login({ onDone }) {
  const { t, language, setLanguage } = usePreferences();
  const captchaRef = useRef(null);
  const [tab, setTab] = useState('password');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [captchaText, setCaptchaText] = useState('');
  const [captchaId, setCaptchaId] = useState('');
  const [captchaKey, setCaptchaKey] = useState(0);
  const [code, setCode] = useState('');
  const [codeSent, setCodeSent] = useState(false);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [busy, setBusy] = useState(false);

  function finishLogin(data) {
    if (!data?.token) {
      throw new Error(t('login.missingToken'));
    }
    setToken(data.token);
    onDone();
  }

  function refreshCaptcha() {
    captchaRef.current?.refresh();
  }

  async function submitPassword(event) {
    event.preventDefault();
    if (!email.trim() || !password) {
      setError(t('login.missingCredentials'));
      return;
    }
    if (!captchaText.trim()) {
      setError(t('login.missingCaptcha'));
      return;
    }
    setBusy(true);
    setError('');
    setInfo('');
    try {
      const data = await authApi.login({
        email: email.trim(),
        password,
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      });
      finishLogin(data);
    } catch (err) {
      setError(err);
      refreshCaptcha();
    } finally {
      setBusy(false);
    }
  }

  async function sendCode(event) {
    event.preventDefault();
    if (!email.trim()) {
      setError(t('login.missingEmail'));
      return;
    }
    if (!EMAIL_RE.test(email.trim())) {
      setError(t('login.badEmail'));
      return;
    }
    if (!captchaText.trim()) {
      setError(t('login.missingCaptcha'));
      return;
    }
    setBusy(true);
    setError('');
    setInfo('');
    try {
      await authApi.loginCode({
        email: email.trim(),
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      });
      setCodeSent(true);
      setInfo('login.codeSent');
    } catch (err) {
      setError(err);
      refreshCaptcha();
    } finally {
      setBusy(false);
    }
  }

  async function verifyCode(event) {
    event.preventDefault();
    if (!email.trim()) {
      setError(t('login.missingEmail'));
      return;
    }
    if (!/^\d{8}$/.test(code.trim())) {
      setError(t('login.badCode'));
      return;
    }
    setBusy(true);
    setError('');
    setInfo('');
    try {
      const data = await authApi.loginCodeVerify({
        email: email.trim(),
        code: code.trim(),
      });
      finishLogin(data);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  function switchTab(next) {
    setTab(next);
    setError('');
    setInfo('');
    setCode('');
    setCodeSent(false);
    setCaptchaText('');
    setCaptchaKey((key) => key + 1);
  }

  function resend() {
    setCodeSent(false);
    setCode('');
    setInfo('');
    setError('');
    setCaptchaText('');
    setCaptchaKey((key) => key + 1);
  }

  return (
    <main className="app-shell login">
      <button
        type="button"
        className="login-language"
        aria-label={t('login.switchLanguage')}
        title={t('login.switchLanguage')}
        onClick={() => setLanguage(language === 'zh' ? 'en' : 'zh')}
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 5h12M9 3v2M5 5c.6 4.5 3.5 7.9 8 10M13 5c-.6 4.5-3.5 7.9-8 10M13 21l4-10 4 10M14.5 17h5" />
        </svg>
        <span lang={language === 'zh' ? 'en' : 'zh-CN'}>{language === 'zh' ? 'EN' : '中文'}</span>
      </button>
      <div className="login-split">
        <section className="login-brand">
          <p className="login-kicker">InvstBot</p>
          <h1>{t('login.headline')}</h1>
          <p>{t('login.lead')}</p>
        </section>
        <div className="login-body">
          <div className="login-card">
            <div className="login-lead">
              <h1>{t('login.title')}</h1>
              <p>
                {tab === 'code'
                  ? t('login.codeHint')
                  : t('login.passwordHint')}
              </p>
            </div>
            <div className="login-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'password'}
                className={`login-tab${tab === 'password' ? ' active' : ''}`}
                onClick={() => switchTab('password')}
              >
                {t('login.passwordTab')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'code'}
                className={`login-tab${tab === 'code' ? ' active' : ''}`}
                onClick={() => switchTab('code')}
              >
                {t('login.codeTab')}
              </button>
            </div>

            {error ? <ErrorNotice error={error} sessionRecovery={false} /> : null}
            {info && !error ? <p className="info" role="status">{t(info)}</p> : null}

            {tab === 'password' ? (
              <form onSubmit={submitPassword}>
                <input
                  type="email"
                  autoComplete="username"
                  placeholder={t('login.email')}
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                />
                <input
                  type="password"
                  autoComplete="current-password"
                  placeholder={t('login.password')}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                />
                <CaptchaField
                  key={`password-${captchaKey}`}
                  ref={captchaRef}
                  id="login-captcha"
                  value={captchaText}
                  onChange={setCaptchaText}
                  onRefresh={setCaptchaId}
                />
                <div className="login-actions">
                  <button type="submit" className="primary" disabled={busy}>
                    {busy ? t('login.submitting') : t('login.submit')}
                  </button>
                </div>
              </form>
            ) : (
              <form onSubmit={codeSent ? verifyCode : sendCode}>
                <p className="login-note">{t('login.codeHint')}</p>
                <input
                  type="email"
                  autoComplete="email"
                  placeholder={t('login.email')}
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                />
                {!codeSent ? (
                  <CaptchaField
                    key={`code-${captchaKey}`}
                    ref={captchaRef}
                    id="login-code-captcha"
                    value={captchaText}
                    onChange={setCaptchaText}
                    onRefresh={setCaptchaId}
                  />
                ) : (
                  <input
                    value={code}
                    onChange={(event) => setCode(event.target.value.replace(/\D/g, '').slice(0, 8))}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    maxLength={8}
                    placeholder={t('login.codePlaceholder')}
                  />
                )}
                <div className="login-actions">
                  <button type="submit" className="primary" disabled={busy}>
                    {busy
                      ? (codeSent ? t('login.submitting') : t('login.sending'))
                      : (codeSent ? t('login.submit') : t('login.sendCode'))}
                  </button>
                  {codeSent ? (
                    <button type="button" className="link" onClick={resend}>
                      {t('login.resend')}
                    </button>
                  ) : null}
                </div>
              </form>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}

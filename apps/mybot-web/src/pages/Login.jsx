import ErrorNotice from '../components/ErrorNotice.jsx';
import { useEffect, useRef, useState } from 'react';
import { authApi, setToken } from '../api.js';
import CaptchaField from '../components/CaptchaField.jsx';
import { usePreferences } from '../components/PreferencesProvider.jsx';
import RegistrationForm from './RegistrationForm.jsx';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function Login({ onDone }) {
  const { t, language, setLanguage } = usePreferences();
  const captchaRef = useRef(null);
  const requestBusy = useRef(false);
  const alive = useRef(true);
  const [view, setView] = useState('login');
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

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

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
    if (requestBusy.current) return;
    if (!email.trim() || !password) {
      setError(t('login.missingCredentials'));
      return;
    }
    if (!captchaText.trim()) {
      setError(t('login.missingCaptcha'));
      return;
    }
    requestBusy.current = true;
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
      if (alive.current) finishLogin(data);
    } catch (err) {
      if (!alive.current) return;
      setError(err);
      refreshCaptcha();
    } finally {
      requestBusy.current = false;
      if (alive.current) setBusy(false);
    }
  }

  async function sendCode(event) {
    event.preventDefault();
    if (requestBusy.current) return;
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
    requestBusy.current = true;
    setBusy(true);
    setError('');
    setInfo('');
    try {
      await authApi.loginCode({
        email: email.trim(),
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      });
      if (!alive.current) return;
      setCodeSent(true);
      setInfo('login.codeSent');
    } catch (err) {
      if (!alive.current) return;
      setError(err);
      refreshCaptcha();
    } finally {
      requestBusy.current = false;
      if (alive.current) setBusy(false);
    }
  }

  async function verifyCode(event) {
    event.preventDefault();
    if (requestBusy.current) return;
    if (!email.trim()) {
      setError(t('login.missingEmail'));
      return;
    }
    if (!/^\d{8}$/.test(code.trim())) {
      setError(t('login.badCode'));
      return;
    }
    requestBusy.current = true;
    setBusy(true);
    setError('');
    setInfo('');
    try {
      const data = await authApi.loginCodeVerify({
        email: email.trim(),
        code: code.trim(),
      });
      if (alive.current) finishLogin(data);
    } catch (err) {
      if (alive.current) setError(err);
    } finally {
      requestBusy.current = false;
      if (alive.current) setBusy(false);
    }
  }

  function switchTab(next) {
    if (requestBusy.current) return;
    setTab(next);
    setError('');
    setInfo('');
    setCode('');
    setCodeSent(false);
    setCaptchaText('');
    setCaptchaKey((key) => key + 1);
  }

  function resend() {
    if (requestBusy.current) return;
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
            {view === 'register' ? <RegistrationForm initialEmail={email} onLogin={finishLogin} onBack={(address) => {
              if (address) setEmail(address);
              setError('');
              setInfo('');
              setCode('');
              setCodeSent(false);
              setCaptchaText('');
              setCaptchaId('');
              setCaptchaKey((key) => key + 1);
              setView('login');
            }} /> : <>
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
                disabled={busy}
                onClick={() => switchTab('password')}
              >
                {t('login.passwordTab')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'code'}
                className={`login-tab${tab === 'code' ? ' active' : ''}`}
                disabled={busy}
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
                  disabled={busy}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                />
                <input
                  type="password"
                  autoComplete="current-password"
                  placeholder={t('login.password')}
                  value={password}
                  disabled={busy}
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
                  disabled={busy}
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
                    disabled={busy}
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
                    <button type="button" className="link" onClick={resend} disabled={busy}>
                      {t('login.resend')}
                    </button>
                  ) : null}
                </div>
              </form>
            )}
            <p className="registration-switch">
              <span>{t('registration.noAccount')}</span>
              <button type="button" className="link" disabled={busy} onClick={() => {
                if (!requestBusy.current) { setError(''); setInfo(''); setView('register'); }
              }}>{t('registration.entry')}</button>
            </p>
            </>}
          </div>
        </div>
      </div>
    </main>
  );
}

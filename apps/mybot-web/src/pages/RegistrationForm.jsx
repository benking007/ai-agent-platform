import { useEffect, useRef, useState } from 'react';
import { authApi } from '../api.js';
import CaptchaField from '../components/CaptchaField.jsx';
import { useTranslation } from '../components/PreferencesProvider.jsx';
import {
  registrationChallenge, registrationCode, registrationEmail, registrationErrorKey,
  registrationTimezone, validateRegistration,
} from '../lib/registrationFlow.js';

export default function RegistrationForm({ initialEmail = '', onLogin, onBack }) {
  const { t } = useTranslation();
  const captchaRef = useRef(null);
  const alive = useRef(true);
  const request = useRef(0);
  const locked = useRef(false);
  // Passwords and the server's pending-registration token exist only in this
  // component's memory. Neither a URL nor browser storage carries a draft.
  const pending = useRef(null);
  const [step, setStep] = useState(1);
  const [email, setEmail] = useState(initialEmail);
  const [password, setPassword] = useState('');
  const [passwordConfirm, setPasswordConfirm] = useState('');
  const [captchaText, setCaptchaText] = useState('');
  const [captchaId, setCaptchaId] = useState('');
  const [captchaKey, setCaptchaKey] = useState(0);
  const [verificationEmail, setVerificationEmail] = useState('');
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [lastSent, setLastSent] = useState(null);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      pending.current = null;
      request.current += 1;
    };
  }, []);

  useEffect(() => {
    if (!lastSent) return undefined;
    const timer = window.setInterval(() => {
      const next = Date.now();
      setNow(next);
      if (next >= lastSent.at + 60_000) window.clearInterval(timer);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [lastSent]);

  const cooldown = lastSent?.email === registrationEmail(email)
    ? Math.max(0, Math.ceil((lastSent.at + 60_000 - now) / 1000)) : 0;

  function freshCaptcha() {
    setCaptchaText('');
    setCaptchaId('');
    setCaptchaKey((value) => value + 1);
  }

  function editDetails(message = '') {
    if (locked.current) return;
    pending.current = null;
    setVerificationEmail('');
    setCode('');
    setError('');
    setInfo(message);
    freshCaptcha();
    setStep(1);
  }

  function changeEmail(value) {
    pending.current = null;
    setVerificationEmail('');
    setCode('');
    setEmail(value);
  }

  async function sendRegistration(event) {
    event.preventDefault();
    if (locked.current || cooldown > 0) return;
    const graphicId = captchaId || captchaRef.current?.getCaptchaId() || '';
    const problem = validateRegistration({ email, password, passwordConfirm, captchaId: graphicId, captchaText });
    if (problem) { setError(problem); return; }
    const address = registrationEmail(email);
    const attempt = ++request.current;
    locked.current = true;
    pending.current = null;
    setBusy(true);
    setError('');
    setInfo('');
    try {
      const data = await authApi.register({
        email: address, password, password_confirm: passwordConfirm,
        captcha_id: graphicId, captcha_text: captchaText.trim(), timezone: registrationTimezone(),
      });
      if (!alive.current || request.current !== attempt) return;
      const challenge = registrationChallenge(data, address);
      if (!challenge) {
        setError('registration.requestFailed');
        freshCaptcha();
        return;
      }
      pending.current = challenge;
      setVerificationEmail(challenge.email);
      setCode('');
      const sentAt = Date.now();
      setNow(sentAt);
      setLastSent({ email: challenge.email, at: sentAt });
      setStep(2);
    } catch (err) {
      if (!alive.current || request.current !== attempt) return;
      setError(registrationErrorKey(err));
      freshCaptcha(); // graphic codes are single-use, including failed requests
    } finally {
      if (request.current === attempt) {
        locked.current = false;
        if (alive.current) setBusy(false);
      }
    }
  }

  async function verifyRegistration(event) {
    event.preventDefault();
    if (locked.current) return;
    const challenge = pending.current;
    if (!challenge || challenge.email !== registrationEmail(email)) {
      editDetails();
      setError('registration.sessionExpired');
      return;
    }
    if (!/^\d{8}$/.test(code)) { setError('login.badCode'); return; }
    const attempt = ++request.current;
    locked.current = true;
    setBusy(true);
    setError('');
    try {
      const data = await authApi.registerVerify({ email: challenge.email, code, register_token: challenge.token });
      if (!alive.current || request.current !== attempt || pending.current !== challenge) return;
      if (!data?.token) {
        pending.current = null;
        setStep(1);
        setVerificationEmail('');
        setCode('');
        freshCaptcha();
        setError('registration.finishFailed');
        return;
      }
      onLogin(data);
      pending.current = null;
      setPassword('');
      setPasswordConfirm('');
    } catch (err) {
      if (!alive.current || request.current !== attempt) return;
      const key = registrationErrorKey(err, 2);
      if (key === 'registration.sessionExpired' || key === 'registration.emailExists') {
        pending.current = null;
        setStep(1);
        setCode('');
        freshCaptcha();
      }
      setError(key);
    } finally {
      if (request.current === attempt) {
        locked.current = false;
        if (alive.current) setBusy(false);
      }
    }
  }

  return <>
    <header className="registration-lead">
      <div className="registration-heading">
        <h1 id="registration-title">{t(step === 1 ? 'registration.title' : 'registration.verifyTitle')}</h1>
        <span aria-label={t('registration.progress', { step })}>{step} / 2</span>
      </div>
      <p id="registration-hint">{t(step === 1 ? 'registration.hint' : 'registration.verifyHint')}</p>
    </header>
    {error ? <p className="registration-error" role="alert">{t(error)}</p> : null}
    {info && !error ? <p className="registration-hint" role="status">{t(info)}</p> : null}
    <form onSubmit={step === 1 ? sendRegistration : verifyRegistration} noValidate aria-busy={busy}
      aria-labelledby="registration-title" aria-describedby="registration-hint">
      <fieldset className="registration-fields" disabled={busy}>
        {step === 1 ? <>
          <label className="registration-field">
            <span>{t('login.email')}</span>
            <input type="email" autoComplete="email" value={email} maxLength={191} required
              onChange={(event) => changeEmail(event.target.value)} />
          </label>
          <label className="registration-field">
            <span>{t('login.password')}</span>
            <input type="password" autoComplete="new-password" value={password} minLength={8} maxLength={128} required
              aria-describedby="registration-password-hint" onChange={(event) => setPassword(event.target.value)} />
          </label>
          <p id="registration-password-hint" className="registration-hint">{t('registration.passwordPolicy')}</p>
          <label className="registration-field">
            <span>{t('registration.confirmPassword')}</span>
            <input type="password" autoComplete="new-password" value={passwordConfirm} maxLength={128} required
              onChange={(event) => setPasswordConfirm(event.target.value)} />
          </label>
          <CaptchaField key={captchaKey} ref={captchaRef} id="registration-captcha" value={captchaText}
            onChange={(value) => setCaptchaText(value.slice(0, 16))} onRefresh={setCaptchaId} />
        </> : <>
          <div className="registration-recipient">
            <span>{t('registration.sentTo')}</span>
            <strong>{verificationEmail}</strong>
          </div>
          <label className="registration-field">
            <span>{t('registration.emailCode')}</span>
            <input className="registration-code" value={code} inputMode="numeric" autoComplete="one-time-code"
              maxLength={8} autoFocus required placeholder={t('login.codePlaceholder')}
              onChange={(event) => setCode(registrationCode(event.target.value))} />
          </label>
        </>}
      </fieldset>
      <div className="login-actions">
        <button type="submit" className="primary" disabled={busy || (step === 1 && cooldown > 0)}>
          {busy ? t(step === 1 ? 'login.sending' : 'registration.verifying')
            : step === 2 ? t('registration.confirmAndLogin')
              : cooldown > 0 ? t('registration.sendWait', { seconds: cooldown }) : t('login.sendCode')}
        </button>
        {step === 2 ? <div className="registration-secondary">
          <button type="button" className="link" disabled={busy} onClick={() => editDetails()}>{t('registration.edit')}</button>
          <button type="button" className="link" disabled={busy || cooldown > 0}
            onClick={() => editDetails('registration.resendHint')}>
            {cooldown > 0 ? t('registration.resendWait', { seconds: cooldown }) : t('login.resend')}
          </button>
        </div> : null}
      </div>
    </form>
    <p className="registration-switch">
      <span>{t('registration.alreadyHaveAccount')}</span>
      <button type="button" className="link" disabled={busy} onClick={() => {
        if (!locked.current) { pending.current = null; onBack(registrationEmail(email)); }
      }}>{t('login.submit')}</button>
    </p>
  </>;
}

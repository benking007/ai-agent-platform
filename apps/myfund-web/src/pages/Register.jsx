import { useRef, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import CaptchaField from '../components/CaptchaField.jsx';
import { authApi, persistAuthSession } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function browserTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    return '';
  }
}

export default function Register() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const captchaRef = useRef(null);
  const [step, setStep] = useState(1);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [captchaText, setCaptchaText] = useState('');
  const [captchaId, setCaptchaId] = useState('');
  const [code, setCode] = useState('');
  const [registerToken, setRegisterToken] = useState('');
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [loading, setLoading] = useState(false);

  const refreshCaptcha = () => {
    captchaRef.current?.refresh();
  };

  const handleStep1 = async (e) => {
    e.preventDefault();
    if (!email.trim() || !password) {
      setError(t('auth.fillCredentials'));
      return;
    }
    if (!EMAIL_RE.test(email.trim())) {
      setError(t('auth.invalidEmail'));
      return;
    }
    if (password.length < 6) {
      setError(t('auth.passwordLength'));
      return;
    }
    if (password !== confirm) {
      setError(t('auth.passwordMismatch'));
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
      const payload = {
        email: email.trim(),
        password,
        password_confirm: confirm,
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      };
      const timezone = browserTimezone();
      if (timezone) payload.preferences = { timezone };
      const data = await authApi.register(payload);
      setRegisterToken(data?.register_token || data?.registerToken || '');
      setStep(2);
      setInfo(t('auth.verifyEmailHint', { email: data?.email || email.trim() }));
    } catch (err) {
      setError(err.message || t('auth.registerFailed'));
    } finally {
      setLoading(false);
      refreshCaptcha();
    }
  };

  const handleStep2 = async (e) => {
    e.preventDefault();
    if (!/^\d{8}$/.test(code.trim())) {
      setError(t('auth.emailCodeInvalid'));
      return;
    }
    setError('');
    setLoading(true);
    try {
      const data = await authApi.registerVerify({
        email: email.trim(),
        code: code.trim(),
        register_token: registerToken,
      });
      const token = persistAuthSession(data, email.trim());
      if (!token) {
        throw new Error(t('auth.loginResponseMissingToken'));
      }
      navigate('/', { replace: true });
    } catch (err) {
      setError(err.message || t('auth.registerFailed'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthCard
      title={step === 1 ? t('auth.register') : t('auth.verifyEmailTitle')}
      subtitle={step === 1 ? t('auth.createAccount') : t('auth.verifyEmailHint', { email: email.trim() })}
    >
      {error && <div className="auth-error">{error}</div>}
      {info && !error && step === 2 && <div className="auth-success">{t('auth.codeSent')}</div>}

      {step === 1 ? (
        <>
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

          <div className="auth-divider">{t('auth.orRegister')}</div>

          <form onSubmit={handleStep1}>
            <div className="auth-field">
              <label className="field-label" htmlFor="reg-email">
                {t('auth.email')}
              </label>
              <input
                id="reg-email"
                className="input"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="email"
                placeholder={t('auth.emailPlaceholder')}
              />
            </div>

            <div className="auth-field">
              <label className="field-label" htmlFor="reg-password">
                {t('auth.password')}
              </label>
              <input
                id="reg-password"
                className="input"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="new-password"
                placeholder={t('auth.passwordMin')}
              />
            </div>

            <div className="auth-field">
              <label className="field-label" htmlFor="reg-confirm">
                {t('auth.confirmPassword')}
              </label>
              <input
                id="reg-confirm"
                className="input"
                type="password"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                autoComplete="new-password"
                placeholder={t('auth.passwordAgain')}
              />
            </div>

            <CaptchaField
              ref={captchaRef}
              id="reg-captcha"
              value={captchaText}
              onChange={setCaptchaText}
              onRefresh={setCaptchaId}
            />

            <button className="btn-primary auth-submit" type="submit" disabled={loading}>
              {loading ? t('auth.registering') : t('auth.nextStep')}
            </button>
          </form>
        </>
      ) : (
        <form onSubmit={handleStep2}>
          <div className="auth-field">
            <label className="field-label" htmlFor="reg-email-code">
              {t('auth.emailCode')}
            </label>
            <input
              id="reg-email-code"
              className="input"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={8}
              placeholder={t('auth.emailCodePlaceholder')}
            />
          </div>

          <button className="btn-primary auth-submit" type="submit" disabled={loading}>
            {loading ? t('auth.verifying') : t('auth.verifyAndRegister')}
          </button>

          <button
            type="button"
            className="auth-link auth-resend"
            onClick={() => {
              setStep(1);
              setCode('');
              setError('');
              setInfo('');
            }}
          >
            {t('auth.backToForm')}
          </button>
        </form>
      )}

      <div className="auth-footer">
        {t('auth.hasAccount')}<Link to="/login">{t('auth.signInDirectly')}</Link>
      </div>
    </AuthCard>
  );
}

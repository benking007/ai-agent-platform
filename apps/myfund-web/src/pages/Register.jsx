import { useRef, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import CaptchaField from '../components/CaptchaField.jsx';
import GoogleLogin from '../components/GoogleLogin.jsx';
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
  const [googleBusy, setGoogleBusy] = useState(false);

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

  const finishGoogleLogin = (data) => {
    if (!persistAuthSession(data, data?.username || '')) {
      setError(t('auth.loginResponseMissingToken'));
      return;
    }
    navigate('/', { replace: true });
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

            <button className="btn-primary auth-submit" type="submit" disabled={loading || googleBusy}>
              {loading ? t('auth.registering') : t('auth.nextStep')}
            </button>
          </form>
          <GoogleLogin disabled={loading} onBusy={setGoogleBusy} onSuccess={finishGoogleLogin} />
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

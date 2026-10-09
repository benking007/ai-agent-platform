import { useRef, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import CaptchaField from '../components/CaptchaField.jsx';
import { authApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function ForgotPassword() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const captchaRef = useRef(null);
  const [step, setStep] = useState(1);
  const [email, setEmail] = useState('');
  const [captchaText, setCaptchaText] = useState('');
  const [captchaId, setCaptchaId] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [loading, setLoading] = useState(false);

  const refreshCaptcha = () => {
    captchaRef.current?.refresh();
  };

  const handleSend = async (e) => {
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
      await authApi.forgot({
        email: email.trim(),
        captcha_id: captchaId || captchaRef.current?.getCaptchaId() || '',
        captcha_text: captchaText.trim(),
      });
      setStep(2);
      setInfo(t('auth.codeSent'));
    } catch (err) {
      setError(err.message || t('common.operationFailed'));
    } finally {
      setLoading(false);
      refreshCaptcha();
    }
  };

  const handleReset = async (e) => {
    e.preventDefault();
    if (!/^\d{8}$/.test(code.trim())) {
      setError(t('auth.emailCodeInvalid'));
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
    setError('');
    setLoading(true);
    try {
      await authApi.reset({
        email: email.trim(),
        code: code.trim(),
        new_password: password,
      });
      navigate('/login', { replace: true, state: { resetSuccess: true } });
    } catch (err) {
      setError(err.message || t('common.operationFailed'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthCard title={t('auth.forgotTitle')} subtitle={t('auth.forgotSubtitle')}>
      {error && <div className="auth-error">{error}</div>}
      {info && !error && <div className="auth-success">{info}</div>}

      {step === 1 ? (
        <form onSubmit={handleSend}>
          <div className="auth-field">
            <label className="field-label" htmlFor="forgot-email">
              {t('auth.email')}
            </label>
            <input
              id="forgot-email"
              className="input"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="email"
              placeholder={t('auth.emailPlaceholder')}
            />
          </div>

          <CaptchaField
            ref={captchaRef}
            id="forgot-captcha"
            value={captchaText}
            onChange={setCaptchaText}
            onRefresh={setCaptchaId}
          />

          <button className="btn-primary auth-submit" type="submit" disabled={loading}>
            {loading ? t('auth.sendingCode') : t('auth.sendCode')}
          </button>
        </form>
      ) : (
        <form onSubmit={handleReset}>
          <p className="auth-hint">{t('auth.verifyEmailHint', { email: email.trim() })}</p>

          <div className="auth-field">
            <label className="field-label" htmlFor="forgot-code">
              {t('auth.emailCode')}
            </label>
            <input
              id="forgot-code"
              className="input"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={8}
              placeholder={t('auth.emailCodePlaceholder')}
            />
          </div>

          <div className="auth-field">
            <label className="field-label" htmlFor="forgot-password">
              {t('auth.newPassword')}
            </label>
            <input
              id="forgot-password"
              className="input"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              placeholder={t('auth.passwordMin')}
            />
          </div>

          <div className="auth-field">
            <label className="field-label" htmlFor="forgot-confirm">
              {t('auth.confirmNewPassword')}
            </label>
            <input
              id="forgot-confirm"
              className="input"
              type="password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
              placeholder={t('auth.passwordAgain')}
            />
          </div>

          <button className="btn-primary auth-submit" type="submit" disabled={loading}>
            {loading ? t('auth.resetting') : t('auth.resetPassword')}
          </button>

          <button
            type="button"
            className="auth-link auth-resend"
            onClick={() => {
              setStep(1);
              setCode('');
              setPassword('');
              setConfirm('');
              setError('');
              setInfo('');
            }}
          >
            {t('auth.backToForm')}
          </button>
        </form>
      )}

      <div className="auth-footer">
        <Link to="/login">{t('auth.backToLogin')}</Link>
      </div>
    </AuthCard>
  );
}

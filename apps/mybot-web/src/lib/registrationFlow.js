const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function registrationEmail(value) {
  return String(value || '').trim().toLowerCase();
}

export function validateRegistration({ email, password, passwordConfirm, captchaId, captchaText }) {
  const address = registrationEmail(email);
  if (!address) return 'login.missingEmail';
  // Shared account storage currently uses VARCHAR(191).
  if (address.length > 191 || !EMAIL_RE.test(address)) return 'login.badEmail';
  if (typeof password !== 'string' || password.length < 8 || password.length > 128
      || !/[A-Za-z]/.test(password) || !/\d/.test(password)) return 'registration.passwordPolicy';
  if (password !== passwordConfirm) return 'registration.passwordMismatch';
  if (!String(captchaText || '').trim()) return 'login.missingCaptcha';
  if (!String(captchaId || '').trim()) return 'registration.captchaUnavailable';
  return '';
}

export function registrationChallenge(data, requestedEmail) {
  const email = registrationEmail(requestedEmail);
  const token = data?.register_token;
  if (data?.sent !== true || registrationEmail(data?.email) !== email
      || typeof token !== 'string' || token.length < 8 || token.length > 128 || !token.trim()) return null;
  return Object.freeze({ email, token });
}

export function registrationCode(value) {
  return String(value || '').replace(/\D/g, '').slice(0, 8);
}

export function registrationErrorKey(error, step = 1) {
  const status = Number(error?.status || 0);
  const text = String(error?.detail || error?.message || error || '');
  if (status === 409 || /邮箱已被注册|email.+(?:already|registered)/i.test(text)) return 'registration.emailExists';
  if (status === 429) return 'registration.tooMany';
  if (/注册会话已过期|注册令牌无效|register.+(?:expired|invalid)/i.test(text)) return 'registration.sessionExpired';
  if (/图形验证码|captcha/i.test(text)) return 'registration.captchaInvalid';
  if (/两次输入的密码不一致|password.+match/i.test(text)) return 'registration.passwordMismatch';
  if (/密码至少|password.+(?:letter|digit|length)/i.test(text)) return 'registration.passwordPolicy';
  if (step === 2 && (status === 400 || /邮箱验证码|email.+code/i.test(text))) return 'registration.codeInvalid';
  return 'registration.requestFailed';
}

export function registrationTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

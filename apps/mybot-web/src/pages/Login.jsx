import { useRef, useState } from 'react';
import { authApi, setToken } from '../api.js';
import CaptchaField from '../components/CaptchaField.jsx';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function Login({ onDone }) {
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
      throw new Error('登录响应缺少 token');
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
      setError('请输入邮箱和密码');
      return;
    }
    if (!captchaText.trim()) {
      setError('请输入图形验证码');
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
      setError(err.message || '登录失败');
      refreshCaptcha();
    } finally {
      setBusy(false);
    }
  }

  async function sendCode(event) {
    event.preventDefault();
    if (!email.trim()) {
      setError('请输入邮箱');
      return;
    }
    if (!EMAIL_RE.test(email.trim())) {
      setError('邮箱格式不正确');
      return;
    }
    if (!captchaText.trim()) {
      setError('请输入图形验证码');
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
      setInfo('验证码已发送，请查收邮箱');
    } catch (err) {
      setError(err.message || '发送失败');
      refreshCaptcha();
    } finally {
      setBusy(false);
    }
  }

  async function verifyCode(event) {
    event.preventDefault();
    if (!email.trim()) {
      setError('请输入邮箱');
      return;
    }
    if (!/^\d{8}$/.test(code.trim())) {
      setError('请输入 8 位邮箱验证码');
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
      setError(err.message || '登录失败');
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
      <div className="login-split">
        <section className="login-brand">
          <p className="login-kicker">mybot</p>
          <h1>和你的助手直接聊</h1>
          <p>像手机聊天一样，把行情、公告和提醒放在一句话里。</p>
        </section>
        <div className="login-body">
          <div className="login-card">
            <div className="login-lead">
              <h1>登录</h1>
              <p>
                {tab === 'code'
                  ? '未注册邮箱验证通过后会自动创建账号并登录'
                  : '使用已有账号继续'}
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
                密码登录
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'code'}
                className={`login-tab${tab === 'code' ? ' active' : ''}`}
                onClick={() => switchTab('code')}
              >
                邮箱验证码
              </button>
            </div>

            {error ? <p className="error">{error}</p> : null}
            {info && !error ? <p className="info">{info}</p> : null}

            {tab === 'password' ? (
              <form onSubmit={submitPassword}>
                <input
                  type="email"
                  autoComplete="username"
                  placeholder="邮箱"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                />
                <input
                  type="password"
                  autoComplete="current-password"
                  placeholder="密码"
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
                    {busy ? '登录中…' : '登录'}
                  </button>
                </div>
              </form>
            ) : (
              <form onSubmit={codeSent ? verifyCode : sendCode}>
                <p className="login-note">未注册邮箱验证通过后会自动创建账号并登录</p>
                <input
                  type="email"
                  autoComplete="email"
                  placeholder="邮箱"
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
                    placeholder="8 位邮箱验证码"
                  />
                )}
                <div className="login-actions">
                  <button type="submit" className="primary" disabled={busy}>
                    {busy
                      ? (codeSent ? '登录中…' : '发送中…')
                      : (codeSent ? '登录' : '发送验证码')}
                  </button>
                  {codeSent ? (
                    <button type="button" className="link" onClick={resend}>
                      重新发送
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

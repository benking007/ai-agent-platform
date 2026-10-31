import { useEffect, useRef, useState } from 'react';
import { setToken } from '../api.js';
import { accountApi } from '../lib/accountApi.js';
import { ACCOUNT_PAGE_SIZE, AVATAR_COLORS, buildAccountCheckoutUrl, buildAccountProfilePatch, formatAccountTime, normalizeAccountProfile, normalizePointSummary, normalizePointTransactions, RECHARGE_TIERS, validateAccountPassword } from '../lib/accountSettings.js';
import { accountSettingsText } from '../lib/accountSettingsStrings.js';
import AccountAvatar from './AccountAvatar.jsx';
import CaptchaField from './CaptchaField.jsx';
import { usePreferences } from './PreferencesProvider.jsx';
import SettingsModalFrame from './SettingsModalFrame.jsx';
import '../settings.css';

function Status({ message, error = false }) { return message ? <p className={`settings-feedback${error ? ' error' : ''}`} role={error ? 'alert' : 'status'}>{message}</p> : null; }

function EmailChange({ profile, onProfile, text, busy, setBusy }) {
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState('');
  const [captchaText, setCaptchaText] = useState('');
  const [sentTo, setSentTo] = useState('');
  const [code, setCode] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState(false);
  const captchaRef = useRef(null);
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const nextEmail = email.trim().toLowerCase();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(nextEmail) || nextEmail === profile.email.toLowerCase()) { setError(true); setMessage('emailInvalid'); return; }
    if (sentTo && !/^\d{6,8}$/.test(code.trim())) { setError(true); setMessage('emailCodeInvalid'); return; }
    if (!sentTo && !captchaText.trim()) { setError(true); setMessage('emailFailed'); return; }
    setBusy(true); setMessage(''); setError(false);
    try {
      if (!sentTo) {
        await accountApi.emailRequest({ email: nextEmail, captcha_id: captchaRef.current?.getCaptchaId() || '', captcha_text: captchaText.trim() });
        setSentTo(nextEmail); setMessage('emailSent');
      } else {
        await accountApi.emailVerify({ email: sentTo, code: code.trim() });
        const next = await accountApi.profile(); onProfile(next); setOpen(false); setSentTo(''); setCode(''); setMessage('saved');
      }
    } catch { setError(true); setMessage('emailFailed'); if (!sentTo) captchaRef.current?.refresh(); }
    finally { setBusy(false); }
  }
  return <div className="settings-email-change"><div className="settings-row"><span>{text('email')}<small className="settings-truncate">{profile.email || '—'}</small></span><button type="button" className="settings-button" disabled={busy} onClick={() => { setOpen((value) => !value); setMessage(''); }}>{text('emailChange')}</button></div>
    {open ? <form className="settings-form settings-email-form" onSubmit={submit}><label>{text('emailNew')}<input type="email" autoComplete="email" value={email} disabled={busy || Boolean(sentTo)} onChange={(event) => setEmail(event.target.value)} required /></label>{sentTo ? <label>{text('emailCode')}<input inputMode="numeric" autoComplete="one-time-code" maxLength={8} value={code} onChange={(event) => setCode(event.target.value)} disabled={busy} required /></label> : <CaptchaField ref={captchaRef} id="account-email-captcha" value={captchaText} onChange={setCaptchaText} />}
      <div className="settings-inline-actions">{sentTo ? <button type="button" className="settings-text-button" disabled={busy} onClick={() => { setSentTo(''); setCode(''); setMessage(''); }}>{text('emailResend')}</button> : <span />}<button type="submit" className="settings-button" disabled={busy}>{text(busy ? 'saving' : sentTo ? 'emailVerify' : 'emailSend')}</button></div></form> : null}
    <Status message={message ? text(message) : ''} error={error} />
  </div>;
}

function PasswordSection({ hasPassword, onSetPassword, onReloginRequired, text, busy, setBusy }) {
  const [form, setForm] = useState({ old_password: '', new_password: '', confirm: '' });
  const [message, setMessage] = useState('');
  const [error, setError] = useState(false);
  async function save(event) {
    event.preventDefault(); if (busy) return;
    const validation = validateAccountPassword(form, hasPassword);
    if (validation) { setMessage(validation); setError(true); return; }
    setBusy(true); setError(false); setMessage('');
    try {
      await accountApi.password({ ...(hasPassword ? { old_password: form.old_password } : {}), new_password: form.new_password });
      setForm({ old_password: '', new_password: '', confirm: '' });
      if (hasPassword) onReloginRequired();
      else { onSetPassword(); setMessage('passwordSaved'); }
    } catch { setError(true); setMessage('passwordFailed'); }
    finally { setBusy(false); }
  }
  return <section className="settings-section"><h3>{text(hasPassword ? 'password' : 'passwordSet')}</h3><form className="settings-card settings-form" onSubmit={save}>
    <p className="settings-help">{text('passwordPolicy')}</p>{hasPassword ? <label>{text('oldPassword')}<input type="password" autoComplete="current-password" maxLength={128} value={form.old_password} disabled={busy} onChange={(event) => setForm((value) => ({ ...value, old_password: event.target.value }))} required /></label> : null}
      <div className="settings-form-grid"><label>{text('newPassword')}<input type="password" autoComplete="new-password" minLength={8} maxLength={128} value={form.new_password} disabled={busy} onChange={(event) => setForm((value) => ({ ...value, new_password: event.target.value }))} required /></label><label>{text('confirmPassword')}<input type="password" autoComplete="new-password" minLength={8} maxLength={128} value={form.confirm} disabled={busy} onChange={(event) => setForm((value) => ({ ...value, confirm: event.target.value }))} required /></label></div>
      <div className="settings-inline-actions"><span /><button type="submit" className="settings-button" disabled={busy}>{text(busy ? 'saving' : 'save')}</button></div>
    <Status message={message ? text(message) : ''} error={error} />
  </form></section>;
}

function RechargeDialog({ username, text, onClose, onRefresh }) {
  const [checkoutUrl, setCheckoutUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const aliveRef = useRef(true);
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false; }; }, []);
  async function choose(amount) {
    if (busy) return;
    setError(false);
    const bridge = window.myfundDesktop;
    if (!bridge?.openCheckout) { setLoaded(false); setCheckoutUrl(buildAccountCheckoutUrl(username, amount)); return; }
    setBusy(true);
    try { const result = await bridge.openCheckout({ username, money: amount }); if (!result?.opened) throw new Error(); if (aliveRef.current) { onRefresh(); onClose(); } }
    catch { if (aliveRef.current) setError(true); }
    finally { if (aliveRef.current) setBusy(false); }
  }
  return <SettingsModalFrame title={text('rechargeTitle')} closeLabel={text('close')} onClose={() => { onRefresh(); onClose(); }} className="settings-checkout-layer" busy={busy}>
    {checkoutUrl ? <div className="settings-checkout"><iframe title={text('rechargeTitle')} src={checkoutUrl} referrerPolicy="no-referrer-when-downgrade" onLoad={() => setLoaded(true)} onError={() => { setLoaded(true); setError(true); }} />{!loaded ? <p className="settings-help" role="status">{text('checkoutLoading')}</p> : null}<p className="settings-help">{text('checkoutHint')} <a href={checkoutUrl} target="_blank" rel="noopener noreferrer">{text('checkoutFallback')}</a></p></div> : <><p className="settings-help">{text('rechargeHint')}</p><div className="settings-recharge-tiers">{RECHARGE_TIERS.map((amount) => <button key={amount} type="button" disabled={busy || !username} onClick={() => choose(amount)}><strong>¥{amount}</strong><span>{(amount * 200).toLocaleString()} {text('rechargePoints')}</span></button>)}</div></>}
    <Status error message={error ? text('rechargeFailed') : ''} />
  </SettingsModalFrame>;
}

function PointsSection({ profile, text, language }) {
  const [summary, setSummary] = useState(null);
  const [transactions, setTransactions] = useState({ items: [], total: 0 });
  const [filters, setFilters] = useState({ type: '', date_from: '', date_to: '', min_points: '', max_points: '' });
  const [applied, setApplied] = useState({});
  const [page, setPage] = useState(1);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [filterError, setFilterError] = useState(false);
  const [rechargeOpen, setRechargeOpen] = useState(false);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(false);
    Promise.all([accountApi.points({ signal: controller.signal }), accountApi.transactions({ ...applied, page, page_size: ACCOUNT_PAGE_SIZE }, { signal: controller.signal })])
      .then(([balance, records]) => { if (!controller.signal.aborted) { setSummary(normalizePointSummary(balance)); setTransactions(normalizePointTransactions(records)); } })
      .catch(() => { if (!controller.signal.aborted) setError(true); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [applied, page, refresh]);
  useEffect(() => { const update = () => setRefresh((value) => value + 1); window.addEventListener('focus', update); return () => window.removeEventListener('focus', update); }, []);
  const number = (value) => Number(value || 0).toLocaleString(language === 'en' ? 'en-US' : 'zh-CN');
  const pages = Math.max(1, Math.ceil(transactions.total / ACCOUNT_PAGE_SIZE));
  function applyFilters(event) {
    event.preventDefault();
    const badDates = filters.date_from && filters.date_to && filters.date_from > filters.date_to;
    const badPoints = Number(filters.min_points) < 0 || Number(filters.max_points) < 0 || (filters.min_points !== '' && filters.max_points !== '' && Number(filters.min_points) > Number(filters.max_points));
    if (badDates || badPoints) { setFilterError(true); return; }
    setFilterError(false); setPage(1); setApplied({ ...filters });
  }
  return <>
    <section className="settings-section"><div className="settings-section-heading"><h3>{text('balance')}</h3><div className="settings-inline-buttons"><button type="button" className="settings-text-button" disabled={loading} onClick={() => setRefresh((value) => value + 1)}>{text('refresh')}</button><button type="button" className="settings-button" onClick={() => setRechargeOpen(true)} disabled={!profile.username}>{text('recharge')}</button></div></div>
      {summary ? <div className="settings-card settings-points-summary"><strong className="settings-balance">{number(summary.balance)}</strong><div className="settings-points-totals">{[['granted', 'total_granted'], ['recharged', 'recharge_total'], ['consumed', 'total_consumed']].map(([label, key]) => <div key={key}><span>{text(label)}</span><strong>{number(summary[key])}</strong></div>)}</div></div> : loading ? <p role="status" className="settings-help">{text('loading')}</p> : null}
    </section>
    <section className="settings-section"><h3>{text('transactions')}</h3><div className="settings-card">
      <form className="settings-transaction-filters" onSubmit={applyFilters}><label>{text('type')}<select value={filters.type} onChange={(event) => setFilters((value) => ({ ...value, type: event.target.value }))}><option value="">{text('allTypes')}</option>{['consume', 'grant', 'admin_adjust'].map((type) => <option key={type} value={type}>{text(type)}</option>)}</select></label>{['date_from', 'date_to', 'min_points', 'max_points'].map((key) => <label key={key}>{text({ date_from: 'dateFrom', date_to: 'dateTo', min_points: 'minPoints', max_points: 'maxPoints' }[key])}<input type={key.startsWith('date') ? 'date' : 'number'} min={key.startsWith('date') ? undefined : 0} value={filters[key]} onChange={(event) => setFilters((value) => ({ ...value, [key]: event.target.value }))} /></label>)}<button type="submit" className="settings-button" disabled={loading}>{text('filter')}</button></form>
      <Status error message={filterError ? text('filtersInvalid') : ''} />
      {error ? <div className="settings-notice" role="alert"><p>{text('transactionLoadFailed')}</p><button type="button" className="settings-button" onClick={() => setRefresh((value) => value + 1)}>{text('retry')}</button></div> : <div className="settings-table-wrap" aria-busy={loading}><table className="settings-table"><thead><tr>{['date', 'type', 'model', 'input', 'output', 'amount', 'note'].map((key) => <th key={key}>{text(key)}</th>)}</tr></thead><tbody>{transactions.items.map((item) => <tr key={item.id}><td>{formatAccountTime(item.created_at, profile.preferences?.timezone, language)}</td><td>{text(['consume', 'grant', 'admin_adjust'].includes(item.type) ? item.type : 'transactionUnknown')}</td><td>{item.model_key || '—'}</td><td>{number(item.tokens_input)}</td><td>{number(item.tokens_output)}</td><td>{Number(item.delta) > 0 ? '+' : ''}{number(item.delta ?? item.points)}</td><td>{item.note || '—'}</td></tr>)}</tbody></table>{!loading && !transactions.items.length ? <p className="settings-notice">{text('emptyTransactions')}</p> : null}</div>}
      <div className="settings-pagination"><button type="button" className="settings-text-button" disabled={loading || page <= 1} onClick={() => setPage((value) => Math.max(1, value - 1))}>{text('previous')}</button><span>{page} / {pages}</span><button type="button" className="settings-text-button" disabled={loading || page >= pages} onClick={() => setPage((value) => Math.min(pages, value + 1))}>{text('next')}</button></div>
    </div></section>
    {rechargeOpen ? <RechargeDialog username={profile.username} text={text} onClose={() => setRechargeOpen(false)} onRefresh={() => setRefresh((value) => value + 1)} /> : null}
  </>;
}

export default function AccountManagementDialog({ profile: initialProfile, onProfile, onClose, onLogout }) {
  const { language } = usePreferences();
  const text = (key) => accountSettingsText(language, key);
  const [profile, setProfile] = useState(() => normalizeAccountProfile(initialProfile));
  const [draft, setDraft] = useState(() => normalizeAccountProfile(initialProfile));
  const [tab, setTab] = useState('profile');
  const [requiresRelogin, setRequiresRelogin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState(false);
  const fileRef = useRef(null);
  const noticeTimer = useRef(null);
  useEffect(() => () => window.clearTimeout(noticeTimer.current), []);
  function updateProfile(next) { const normalized = normalizeAccountProfile(next); setProfile(normalized); setDraft(normalized); onProfile?.(normalized); }
  function showSaved() { setMessage('saved'); window.clearTimeout(noticeTimer.current); noticeTimer.current = window.setTimeout(() => setMessage(''), 3000); }
  async function saveProfile(event) {
    event.preventDefault(); if (busy) return;
    const submitter = event.nativeEvent?.submitter;
    let body; try { body = buildAccountProfilePatch(draft); } catch { setError(true); setMessage('profileRequired'); return; }
    setBusy(true); setError(false); setMessage('');
    try { updateProfile(await accountApi.patch(body)); showSaved(); }
    catch { setError(true); setMessage('saveFailed'); }
    finally {
      setBusy(false);
      window.requestAnimationFrame(() => { if (submitter?.isConnected && document.activeElement === document.body) submitter.focus({ preventScroll: true }); });
    }
  }
  async function upload(file) {
    if (!file || busy) return;
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size > 5 * 1024 * 1024 || !file.size) { setError(true); setMessage('avatarInvalid'); return; }
    setBusy(true); setError(false); setMessage('');
    try {
      const next = await accountApi.uploadAvatar(file);
      // Upload changes only the persisted avatar. Keep an unsaved name/text draft.
      setProfile(next); setDraft((value) => ({ ...value, avatar_type: 'image', avatar_url: next.avatar_url, avatar_file_qs: next.avatar_file_qs, avatar_updated_at: Date.now() })); onProfile?.(next); showSaved();
    } catch { setError(true); setMessage('saveFailed'); }
    finally { setBusy(false); if (fileRef.current) fileRef.current.value = ''; }
  }
  function logout() { onClose(); if (onLogout) void onLogout(); else { setToken(''); window.location.assign('/login'); } }
  if (requiresRelogin) return <SettingsModalFrame title={text('account')} onClose={logout} closeLabel={text('close')} className="settings-account-layer"><p className="settings-help" role="status">{text('passwordRelogin')}</p><div className="settings-inline-actions"><span /><button type="button" className="settings-button" onClick={logout}>{text('signInAgain')}</button></div></SettingsModalFrame>;
  return <SettingsModalFrame title={text('account')} onClose={onClose} closeLabel={text('close')} busy={busy} className="settings-account-layer" sidebar={<><div className="settings-nav-title">{text('account')}</div>{['profile', 'points'].map((key) => <button key={key} type="button" className={`settings-nav-item${tab === key ? ' active' : ''}`} aria-current={tab === key ? 'page' : undefined} disabled={busy} onClick={() => setTab(key)}>{text(key)}</button>)}</>}>
    {tab === 'points' ? <PointsSection profile={profile} text={text} language={language} /> : <>
      <section className="settings-section"><h3>{text('profile')}</h3><form className="settings-card settings-form" onSubmit={saveProfile}>
        <div className="settings-avatar-editor"><AccountAvatar profile={draft} className="large" /><div className="settings-avatar-controls"><div className="settings-segment" role="group" aria-label={text('avatar')}>{['text', 'image'].map((type) => <button type="button" key={type} aria-pressed={draft.avatar_type === type} disabled={busy} onClick={() => setDraft((value) => ({ ...value, avatar_type: type }))}>{text(type === 'text' ? 'avatarText' : 'avatarImage')}</button>)}</div>
          {draft.avatar_type === 'text' ? <><input aria-label={text('avatarText')} value={draft.avatar_text} maxLength={2} disabled={busy} onChange={(event) => setDraft((value) => ({ ...value, avatar_text: event.target.value }))} /><div className="settings-color-palette" role="group" aria-label={text('avatarColor')}>{AVATAR_COLORS.map((color) => <button type="button" key={color} style={{ backgroundColor: color }} aria-label={color} aria-pressed={draft.avatar_color === color} disabled={busy} onClick={() => setDraft((value) => ({ ...value, avatar_color: color }))} />)}</div></> : <><input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(event) => upload(event.target.files?.[0])} /><button type="button" className="settings-button" disabled={busy} onClick={() => fileRef.current?.click()}>{text('upload')}</button><p className="settings-help">{text('uploadHint')}</p></>}
        </div></div><label>{text('name')}<input value={draft.display_name} maxLength={100} autoComplete="name" disabled={busy} onChange={(event) => setDraft((value) => ({ ...value, display_name: event.target.value }))} required /></label><div className="settings-inline-actions"><span /><button type="submit" className="settings-button" disabled={busy}>{text(busy ? 'saving' : 'save')}</button></div><Status message={message ? text(message) : ''} error={error} />
      </form></section>
      <section className="settings-section"><div className="settings-card"><EmailChange profile={profile} onProfile={updateProfile} text={text} busy={busy} setBusy={setBusy} /></div></section>
      <PasswordSection hasPassword={profile.has_password} onSetPassword={() => updateProfile({ ...profile, has_password: true })} onReloginRequired={() => setRequiresRelogin(true)} text={text} busy={busy} setBusy={setBusy} />
      <section className="settings-section"><h3>{text('linkedAccounts')}</h3><div className="settings-card"><div className="settings-row"><span>Google</span><span className="settings-help">{text(profile.google_sub ? 'googleLinked' : 'googleUnlinked')}</span></div>{!profile.google_sub ? <p className="settings-help">{text('googleHint')}</p> : null}</div></section>
      <div className="settings-account-footer"><button type="button" className="settings-text-button" disabled={busy} onClick={logout}>{text('logout')}</button></div>
    </>}
  </SettingsModalFrame>;
}

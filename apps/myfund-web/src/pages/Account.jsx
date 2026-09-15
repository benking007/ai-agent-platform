import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { readCachedUser, resolveAvatarImageSrc, userApi } from '../api/client.js';
import {
  AUTO_TIMEZONE,
  COMMON_TIMEZONES,
  CUSTOM_TIMEZONE,
  formatUserTime,
  resolveUserTimezone,
  timezoneChoiceFor,
  timezoneFromUser,
} from '../lib/time.js';
import { languageOptions, useTranslation } from '../lib/i18n.js';
import { buildProfilePatch } from '../lib/profilePayload.js';
import { RECHARGE_TIERS, openRechargeCheckout } from '../lib/rechargeCheckout.js';
import '../styles/account.css';

const AVATAR_COLORS = ['#111111', '#5B5BD6', '#0C7C86', '#B45309', '#B42318', '#8B5CF6', '#047857', '#DB2777'];
const PAGE_SIZE = 10;

function normalizeProfile(user = {}) {
  const displayName = user.display_name || user.name || user.username || '';
  return {
    ...user,
    display_name: displayName,
    email: user.email || '',
    avatar_type: user.avatar_type === 'image' ? 'image' : 'text',
    avatar_text: String(user.avatar_text || displayName || 'U').slice(0, 2),
    avatar_color: user.avatar_color || AVATAR_COLORS[0],
    avatar_url: user.avatar_url || null,
    google_sub: user.google_sub || null,
    has_password: user.has_password !== false,
    preferences: { theme: 'light', language: 'zh', ...(user.preferences || {}) },
  };
}

function normalizeSummary(data = {}) {
  return {
    balance: Number(data.balance || 0),
    total_granted: Number(data.total_granted || 0),
    total_consumed: Number(data.total_consumed || 0),
    recharge_total: Number(data.recharge_total || 0),
  };
}

function normalizeTransactions(data = {}) {
  const items = Array.isArray(data) ? data : data.items;
  return {
    items: Array.isArray(items) ? items : [],
    total: Number(data.total || (Array.isArray(items) ? items.length : 0)),
    page: Number(data.page || 1),
    page_size: Number(data.page_size || PAGE_SIZE),
  };
}

function formatDate(value, language) {
  return formatUserTime(value, {
    timezone: resolveUserTimezone(readCachedUser()),
    language,
    style: 'medium',
  }) || '—';
}

function browserTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    return '';
  }
}

function formatNumber(value, language) {
  const number = Number(value);
  return Number.isFinite(number)
    ? number.toLocaleString(language === 'en' ? 'en-US' : 'zh-CN')
    : '—';
}

function avatarTextFor(profile, fallback = 'U') {
  return String(profile.avatar_text || profile.display_name || profile.username || fallback)
    .slice(0, 2)
    .toUpperCase();
}

function Avatar({ profile, large = false }) {
  const alt = profile.display_name || profile.username || 'avatar';
  const src = profile.avatar_type === 'image'
    ? resolveAvatarImageSrc(profile.avatar_url, {
        fileQs: profile.avatar_file_qs,
        version: profile.avatar_updated_at,
      })
    : '';
  if (src) {
    return <img className={`account-avatar${large ? ' large' : ''}`} src={src} alt={alt} />;
  }
  return (
    <span
      className={`account-avatar${large ? ' large' : ''}`}
      style={{ backgroundColor: profile.avatar_color }}
      aria-hidden="true"
    >
      {avatarTextFor(profile)}
    </span>
  );
}

function ChevronIcon() {
  return <span className="account-nav-chevron" aria-hidden="true">›</span>;
}

function AccountNav({ section, onSectionChange, profile, language, onLanguageChange, t }) {
  return (
    <aside className="account-sidebar">
      <Link to="/" className="account-back-link">‹ <span>{t('account.returnHome')}</span></Link>
      <div className="account-sidebar-title">{t('account.title')}</div>
      <nav className="account-section-nav" aria-label={t('account.title')}>
        <button
          type="button"
          className={section === 'account' ? 'active' : ''}
          onClick={() => onSectionChange('account')}
        >
          <span className="account-nav-icon">○</span>
          <span>{t('account.account')}</span>
          <ChevronIcon />
        </button>
        <button
          type="button"
          className={section === 'points' ? 'active' : ''}
          onClick={() => onSectionChange('points')}
        >
          <span className="account-nav-icon">✦</span>
          <span>{t('account.points')}</span>
          <ChevronIcon />
        </button>
      </nav>
      <div className="account-sidebar-bottom">
        <div className="account-language-row">
          <span>{t('nav.language')}</span>
          <select value={language} onChange={(event) => onLanguageChange(event.target.value)} aria-label={t('nav.language')}>
            {languageOptions.map((option) => (
              <option key={option.value} value={option.value}>{t(option.labelKey)}</option>
            ))}
          </select>
        </div>
        <div className="account-sidebar-user">
          <Avatar profile={profile} />
          <div>
            <div>{profile.display_name || profile.username || t('nav.userNotLoggedIn')}</div>
            <small>{profile.email || profile.username || ''}</small>
          </div>
        </div>
      </div>
    </aside>
  );
}

function ProfileSection({
  profile,
  setProfile,
  onSave,
  onUpload,
  saving,
  uploading,
  notice,
  error,
  timezoneChoice,
  setTimezoneChoice,
  customTimezone,
  setCustomTimezone,
  onSaveTimezone,
  timezoneSaving,
  t,
}) {
  const fileRef = useRef(null);
  return (
    <div className="account-content-section">
      <div className="account-section-heading">
        <div>
          <h2>{t('account.account')}</h2>
          <p>{t('account.accountDescription')}</p>
        </div>
      </div>

      {error && <div className="account-alert error" role="alert">{error}</div>}
      {notice && <div className="account-alert success" role="status">{notice}</div>}

      <form className="account-card account-profile-form" onSubmit={onSave}>
        <div className="account-form-card-title">{t('account.avatar')}</div>
        <div className="account-avatar-editor">
          <Avatar profile={profile} large />
          <div className="account-avatar-controls">
            <div className="account-choice-tabs" role="tablist" aria-label={t('account.avatar')}>
              <button
                type="button"
                className={profile.avatar_type === 'text' ? 'active' : ''}
                onClick={() => setProfile((prev) => ({ ...prev, avatar_type: 'text' }))}
              >
                {t('account.avatarText')}
              </button>
              <button
                type="button"
                className={profile.avatar_type === 'image' ? 'active' : ''}
                onClick={() => setProfile((prev) => ({ ...prev, avatar_type: 'image' }))}
              >
                {t('account.avatarImage')}
              </button>
            </div>
            {profile.avatar_type === 'text' ? (
              <>
                <input
                  className="input account-avatar-text-input"
                  value={profile.avatar_text}
                  maxLength={2}
                  onChange={(event) => setProfile((prev) => ({ ...prev, avatar_text: event.target.value.slice(0, 2) }))}
                  placeholder={t('account.avatarTextHint')}
                  aria-label={t('account.avatarText')}
                />
                <div className="account-color-label">{t('account.avatarColor')}</div>
                <div className="account-color-palette" role="radiogroup" aria-label={t('account.avatarColor')}>
                  {AVATAR_COLORS.map((color) => (
                    <button
                      type="button"
                      key={color}
                      className={`account-color-swatch${profile.avatar_color === color ? ' active' : ''}`}
                      style={{ backgroundColor: color }}
                      aria-label={color}
                      aria-checked={profile.avatar_color === color}
                      role="radio"
                      onClick={() => setProfile((prev) => ({ ...prev, avatar_color: color }))}
                    />
                  ))}
                </div>
              </>
            ) : (
              <>
                <input
                  ref={fileRef}
                  className="account-file-input"
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  onChange={(event) => onUpload(event.target.files?.[0])}
                />
                <button type="button" className="btn-secondary account-upload-button" disabled={uploading} onClick={() => fileRef.current?.click()}>
                  {uploading ? t('common.submitting') : profile.avatar_url ? t('account.replaceImage') : t('account.uploadImage')}
                </button>
                <div className="account-help-text">{t('account.avatarUploadHint')}</div>
              </>
            )}
          </div>
        </div>

        <div className="account-form-grid">
          <label>
            <span className="field-label">{t('account.displayName')}</span>
            <input
              className="input"
              value={profile.display_name}
              onChange={(event) => setProfile((prev) => ({ ...prev, display_name: event.target.value }))}
              placeholder={t('account.displayNamePlaceholder')}
            />
          </label>
          <label>
            <span className="field-label">{t('account.email')}</span>
            <input
              className="input"
              type="email"
              value={profile.email}
              onChange={(event) => setProfile((prev) => ({ ...prev, email: event.target.value }))}
              placeholder={t('account.emailPlaceholder')}
            />
          </label>
        </div>
        <div className="account-form-actions">
          <button type="submit" className="btn-primary" disabled={saving}>
            {saving ? t('common.saving') : t('account.saveProfile')}
          </button>
        </div>
      </form>

      <section className="account-card account-timezone-card">
        <div className="account-form-card-title">{t('settings.timezone')}</div>
        <p className="account-help-text">{t('settings.timezoneHint')}</p>
        <label>
          <span className="field-label">{t('settings.timezone')}</span>
          <select
            id="user-timezone"
            className="input"
            value={timezoneChoice}
            disabled={timezoneSaving}
            onChange={(event) => {
              const value = event.target.value;
              setTimezoneChoice(value);
              if (value !== AUTO_TIMEZONE && value !== CUSTOM_TIMEZONE) setCustomTimezone(value);
            }}
          >
            <option value={AUTO_TIMEZONE}>{t('settings.timezoneAuto')}</option>
            {COMMON_TIMEZONES.map((timezone) => <option key={timezone} value={timezone}>{timezone}</option>)}
            <option value={CUSTOM_TIMEZONE}>{t('settings.timezoneManual')}</option>
          </select>
        </label>
        {timezoneChoice === CUSTOM_TIMEZONE && (
          <label>
            <span className="field-label">{t('settings.timezoneManual')}</span>
            <input
              id="user-timezone-custom"
              className="input"
              value={customTimezone}
              placeholder="Asia/Kolkata"
              disabled={timezoneSaving}
              onChange={(event) => setCustomTimezone(event.target.value)}
            />
          </label>
        )}
        <div className="account-form-actions">
          <button type="button" className="btn-primary" disabled={timezoneSaving} onClick={onSaveTimezone}>
            {timezoneSaving ? t('common.saving') : t('common.save')}
          </button>
        </div>
      </section>

      <PasswordCard t={t} hasPassword={profile.has_password} />

      <div className="account-card linked-account-card">
        <div className="account-form-card-title">{t('account.linkedAccounts')}</div>
        <div className="linked-account-row">
          <div className="google-mark">G</div>
          <div className="linked-account-copy">
            <strong>Google</strong>
            <span>{profile.google_sub ? t('account.googleLinked') : t('account.googleNotLinked')}</span>
          </div>
          <span className={`linked-account-status${profile.google_sub ? ' linked' : ''}`}>
            {profile.google_sub ? (profile.email || t('account.googleLinked')) : t('account.googleNotLinked')}
          </span>
        </div>
        <p className="account-help-text">{t('account.googleLinkedHint')}</p>
      </div>
    </div>
  );
}

function PasswordCard({ t, hasPassword = true }) {
  const [form, setForm] = useState({ old_password: '', new_password: '', confirm: '' });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const submit = async (event) => {
    event.preventDefault();
    setError('');
    setNotice('');
    if ((hasPassword && !form.old_password) || !form.new_password || !form.confirm) {
      setError(t('account.passwordRequired'));
      return;
    }
    if (form.new_password.length < 6) {
      setError(t('account.passwordMin'));
      return;
    }
    if (form.new_password !== form.confirm) {
      setError(t('account.passwordMismatch'));
      return;
    }
    setSaving(true);
    try {
      await userApi.changePassword({
        ...(hasPassword ? { old_password: form.old_password } : {}),
        new_password: form.new_password,
      });
      setForm({ old_password: '', new_password: '', confirm: '' });
      setNotice(t('account.passwordChanged'));
    } catch (err) {
      setError(err.status === 400 ? t('account.oldPasswordWrong') : (err.message || t('common.operationFailed')));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form className="account-card account-password-card" onSubmit={submit}>
      <div className="account-form-card-title">{hasPassword ? t('account.changePassword') : t('account.setPassword')}</div>
      {error && <div className="account-alert error" role="alert">{error}</div>}
      {notice && <div className="account-alert success" role="status">{notice}</div>}
      {!hasPassword && <p className="account-hint">{t('account.setPasswordHint')}</p>}
      <div className="account-form-grid account-password-grid">
        {hasPassword && (
          <label>
            <span className="field-label">{t('account.oldPassword')}</span>
            <input className="input" type="password" autoComplete="current-password" value={form.old_password} onChange={(event) => setForm((prev) => ({ ...prev, old_password: event.target.value }))} />
          </label>
        )}
        <label>
          <span className="field-label">{t('account.newPassword')}</span>
          <input className="input" type="password" autoComplete="new-password" value={form.new_password} onChange={(event) => setForm((prev) => ({ ...prev, new_password: event.target.value }))} />
        </label>
        <label>
          <span className="field-label">{t('account.confirmNewPassword')}</span>
          <input className="input" type="password" autoComplete="new-password" value={form.confirm} onChange={(event) => setForm((prev) => ({ ...prev, confirm: event.target.value }))} />
        </label>
      </div>
      <div className="account-form-actions">
        <button type="submit" className="btn-secondary" disabled={saving}>{saving ? t('common.saving') : t('account.changePasswordButton')}</button>
      </div>
    </form>
  );
}

function typeLabel(type, t) {
  if (type === 'consume') return t('account.consume');
  if (type === 'grant') return t('account.grant');
  if (type === 'admin_adjust') return t('account.adminAdjust');
  return type || t('account.transactionUnknown');
}

function PointsSection({ language, t, username }) {
  const [summary, setSummary] = useState(normalizeSummary());
  const [billing, setBilling] = useState([]);
  const [transactions, setTransactions] = useState(normalizeTransactions());
  const [filters, setFilters] = useState({ type: '', date_from: '', date_to: '', min_points: '', max_points: '' });
  const [appliedFilters, setAppliedFilters] = useState(filters);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [rechargeOpen, setRechargeOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    Promise.all([
      userApi.pointsSummary(),
      userApi.transactions({ page: 1, page_size: 100 }),
    ])
      .then(([summaryData, billingData]) => {
        if (cancelled) return;
        setSummary(normalizeSummary(summaryData));
        const all = normalizeTransactions(billingData).items;
        setBilling(all.filter((item) => ['grant', 'admin_adjust'].includes(item.type) && Number(item.delta) > 0));
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('account.pointsLoadFailed'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    userApi.transactions({ ...appliedFilters, page, page_size: PAGE_SIZE })
      .then((data) => {
        if (!cancelled) setTransactions(normalizeTransactions(data));
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('account.transactionsLoadFailed'));
      });
    return () => { cancelled = true; };
  }, [appliedFilters, page, t]);

  const totalPages = Math.max(1, Math.ceil((transactions.total || 0) / PAGE_SIZE));
  const applyFilters = (event) => {
    event.preventDefault();
    setPage(1);
    setAppliedFilters({ ...filters });
  };

  if (loading && !summary.balance && !billing.length) {
    return <div className="account-state">{t('common.loading')}</div>;
  }

  return (
    <div className="account-content-section points-section">
      <div className="account-section-heading points-heading">
        <div>
          <h2>{t('account.points')}</h2>
          <p>{t('account.pointsDescription')}</p>
        </div>
        <button type="button" className="btn-primary" onClick={() => setRechargeOpen(true)}>{t('account.recharge')}</button>
      </div>
      {error && <div className="account-alert error" role="alert">{error}</div>}

      <div className="points-overview-card">
        <div className="points-balance-label">{t('account.remainingPoints')}</div>
        <div className="points-balance-value">{formatNumber(summary.balance, language)}</div>
        <div className="points-summary-grid">
          <div><span>{t('account.totalGranted')}</span><strong>{formatNumber(summary.total_granted, language)}</strong></div>
          <div><span>{t('account.rechargeTotal')}</span><strong>{formatNumber(summary.recharge_total, language)}</strong></div>
          <div><span>{t('account.totalConsumed')}</span><strong>{formatNumber(summary.total_consumed, language)}</strong></div>
        </div>
      </div>

      <section className="account-card transaction-section">
        <div className="transaction-heading">
          <div><h3>{t('account.billings')}</h3><p>{t('account.billingHint')}</p></div>
        </div>
        <TransactionTable items={billing} mode="billing" language={language} t={t} />
      </section>

      <section className="account-card transaction-section">
        <div className="transaction-heading">
          <div><h3>{t('account.consumption')}</h3><p>{t('account.consumptionHint')}</p></div>
        </div>
        <form className="transaction-filters" onSubmit={applyFilters}>
          <label><span>{t('account.transactionType')}</span><select value={filters.type} onChange={(event) => setFilters((prev) => ({ ...prev, type: event.target.value }))}>
            <option value="">{t('account.allTypes')}</option>
            <option value="consume">{t('account.consume')}</option>
            <option value="grant">{t('account.grant')}</option>
            <option value="admin_adjust">{t('account.adminAdjust')}</option>
          </select></label>
          <label><span>{t('account.dateFrom')}</span><input type="date" value={filters.date_from} onChange={(event) => setFilters((prev) => ({ ...prev, date_from: event.target.value }))} /></label>
          <label><span>{t('account.dateTo')}</span><input type="date" value={filters.date_to} onChange={(event) => setFilters((prev) => ({ ...prev, date_to: event.target.value }))} /></label>
          <label><span>{t('account.minPoints')}</span><input type="number" min="0" value={filters.min_points} onChange={(event) => setFilters((prev) => ({ ...prev, min_points: event.target.value }))} /></label>
          <label><span>{t('account.maxPoints')}</span><input type="number" min="0" value={filters.max_points} onChange={(event) => setFilters((prev) => ({ ...prev, max_points: event.target.value }))} /></label>
          <button type="submit" className="btn-secondary">{t('account.query')}</button>
        </form>
        <TransactionTable items={transactions.items} mode="usage" language={language} t={t} />
        <div className="transaction-pagination">
          <button type="button" className="btn-ghost" disabled={page <= 1} onClick={() => setPage((value) => Math.max(1, value - 1))}>{t('common.previous')}</button>
          <span>{t('common.page', { page })} / {totalPages}</span>
          <button type="button" className="btn-ghost" disabled={page >= totalPages} onClick={() => setPage((value) => Math.min(totalPages, value + 1))}>{t('common.next')}</button>
        </div>
      </section>

      {rechargeOpen && (
        <div className="modal-overlay" onClick={() => setRechargeOpen(false)}>
          <div className="modal-card account-recharge-modal" role="dialog" aria-modal="true" onClick={(event) => event.stopPropagation()}>
            <div className="modal-header"><h2 className="modal-title">{t('account.rechargeTitle')}</h2><button type="button" className="modal-close" onClick={() => setRechargeOpen(false)} aria-label={t('common.close')}>×</button></div>
            <p className="modal-desc">{t('account.rechargeDescription')}</p>
            <div className="account-recharge-tiers">
              {RECHARGE_TIERS.map((money) => (
                <button
                  key={money}
                  type="button"
                  className="btn-secondary account-recharge-tier"
                  onClick={() => openRechargeCheckout(username, money)}
                >
                  {t('account.rechargeTier', { amount: money })}
                </button>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function TransactionTable({ items, mode, language, t }) {
  if (!items.length) return <div className="account-empty-table">{mode === 'billing' ? t('account.noBilling') : t('account.noTransactions')}</div>;
  return (
    <div className="transaction-table-wrap">
      <table className="transaction-table">
        <thead>
          <tr>
            <th>{t('account.time')}</th>
            {mode === 'billing' ? <><th>{t('account.transactionType')}</th><th>{t('account.amount')}</th><th>{t('account.note')}</th></> : <><th>{t('account.transactionType')}</th><th>{t('account.model')}</th><th>{t('account.inputTokens')}</th><th>{t('account.outputTokens')}</th><th>{t('account.amount')}</th><th>{t('account.note')}</th></>}
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.id}>
              <td>{formatDate(item.created_at, language)}</td>
              <td>{typeLabel(item.type, t)}</td>
              {mode === 'billing' ? (
                <><td className="points-positive">+{formatNumber(item.delta ?? item.points, language)}</td><td>{item.note || '—'}</td></>
              ) : (
                <><td>{item.model_key || '—'}</td><td>{formatNumber(item.tokens_input, language)}</td><td>{formatNumber(item.tokens_output, language)}</td><td className={Number(item.delta) < 0 ? 'points-negative' : 'points-positive'}>{Number(item.delta) > 0 ? '+' : ''}{formatNumber(item.delta ?? item.points, language)}</td><td>{item.note || '—'}</td></>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function Account() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { t, language, theme, setLanguage } = useTranslation();
  const [profile, setProfile] = useState(() => normalizeProfile(readCachedUser()));
  const [section, setSection] = useState(searchParams.get('tab') === 'points' ? 'points' : 'account');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [timezoneChoice, setTimezoneChoice] = useState(() => timezoneChoiceFor(timezoneFromUser(readCachedUser())));
  const [customTimezone, setCustomTimezone] = useState(() => timezoneFromUser(readCachedUser()));
  const [timezoneSaving, setTimezoneSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    userApi.profile()
      .then((data) => {
        if (!cancelled) {
          setProfile(normalizeProfile(data));
          const timezone = timezoneFromUser(data);
          setTimezoneChoice(timezoneChoiceFor(timezone));
          setCustomTimezone(timezone);
        }
      })
      .catch((err) => { if (!cancelled) setError(err.message || t('account.profileLoadFailed')); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [t]);

  useEffect(() => {
    const next = searchParams.get('tab') === 'points' ? 'points' : 'account';
    if (next !== section) setSection(next);
  }, [searchParams, section]);

  const selectSection = (next) => {
    setSection(next);
    setSearchParams(next === 'points' ? { tab: 'points' } : {}, { replace: true });
  };

  const saveProfile = async (event) => {
    event.preventDefault();
    setSaving(true);
    setNotice('');
    setError('');
    try {
      const next = await userApi.patch(
        buildProfilePatch(profile, { theme, language }),
      );
      setProfile(normalizeProfile(next));
      setNotice(t('account.profileSaved'));
    } catch (err) {
      setError(err.message || t('common.operationFailed'));
    } finally {
      setSaving(false);
    }
  };

  const saveTimezone = async () => {
    setTimezoneSaving(true);
    setNotice('');
    setError('');
    try {
      const cachedUser = readCachedUser();
      const currentPreferences = profile?.preferences && typeof profile.preferences === 'object'
        ? profile.preferences
        : cachedUser?.preferences && typeof cachedUser.preferences === 'object'
          ? cachedUser.preferences
          : {};
      const timezone = timezoneChoice === AUTO_TIMEZONE
        ? browserTimezone()
        : timezoneChoice === CUSTOM_TIMEZONE
          ? customTimezone.trim()
          : timezoneChoice;
      const updated = await userApi.patch({
        preferences: { ...currentPreferences, timezone },
      });
      const cached = readCachedUser();
      const savedUser = cached?.preferences ? cached : updated;
      const savedTimezone = timezoneFromUser(savedUser);
      setProfile(normalizeProfile(savedUser));
      setTimezoneChoice(timezoneChoiceFor(savedTimezone));
      setCustomTimezone(savedTimezone);
      setNotice(t('settings.timezoneSaved'));
    } catch {
      setError(t('settings.timezoneSaveFailed'));
    } finally {
      setTimezoneSaving(false);
    }
  };

  const uploadAvatar = async (file) => {
    if (!file) return;
    setNotice('');
    setError('');
    if (!file.type.startsWith('image/')) {
      setError(t('account.avatarInvalid'));
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setError(t('account.avatarTooLarge'));
      return;
    }
    setUploading(true);
    try {
      const result = await userApi.uploadAvatar(file);
      setProfile((prev) => normalizeProfile({
        ...prev,
        ...result,
        avatar_type: 'image',
        avatar_url: result?.avatar_url || prev.avatar_url,
      }));
      setNotice(t('account.profileSaved'));
    } catch (err) {
      setError(err.message || t('account.avatarUploadFailed'));
    } finally {
      setUploading(false);
    }
  };

  const content = useMemo(() => {
    if (section === 'points') return <PointsSection language={language} t={t} username={profile.username} />;
    return (
      <ProfileSection
        profile={profile}
        setProfile={setProfile}
        onSave={saveProfile}
        onUpload={uploadAvatar}
        saving={saving}
        uploading={uploading}
        notice={notice}
        error={error}
        timezoneChoice={timezoneChoice}
        setTimezoneChoice={setTimezoneChoice}
        customTimezone={customTimezone}
        setCustomTimezone={setCustomTimezone}
        onSaveTimezone={saveTimezone}
        timezoneSaving={timezoneSaving}
        t={t}
      />
    );
  }, [section, language, t, profile, profile.username, saving, uploading, notice, error, timezoneChoice, customTimezone, timezoneSaving]);

  return (
    <div className="account-page">
      <AccountNav
        section={section}
        onSectionChange={selectSection}
        profile={profile}
        language={language}
        onLanguageChange={(next) => {
          setLanguage(next);
          userApi.patch({ preferences: { language: next } }).catch(() => {});
        }}
        t={t}
      />
      <main className="account-main">
        {loading && !profile.username && <div className="account-state">{t('common.loading')}</div>}
        {content}
      </main>
    </div>
  );
}

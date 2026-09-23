import { Fragment, useCallback, useEffect, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import {
  adminUsersApi,
  readCachedUser,
  userApi,
} from '../api/client.js';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

function numberValue(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? Math.trunc(number) : fallback;
}

function normalizeUser(item = {}) {
  return {
    ...item,
    id: item.id,
    username: String(item.username ?? ''),
    email: String(item.email ?? ''),
    role: item.role === 'admin' ? 'admin' : 'user',
    enabled: item.enabled !== false && item.enabled !== 0 && item.enabled !== '0',
    balance: numberValue(item.balance),
    total_granted: numberValue(item.total_granted),
    created_at: item.created_at ?? '',
  };
}

function readTotal(payload) {
  if (payload == null || Array.isArray(payload) || payload.total == null || payload.total === '') return null;
  const total = Number(payload.total);
  return Number.isFinite(total) && total >= 0 ? Math.trunc(total) : null;
}

function usersFromResponse(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) throw new Error(translateLabel ? translateLabel('admin.usersResponseInvalid') : '用户列表响应格式无效');
  return { users: items.map(normalizeUser), total: readTotal(payload) };
}

function formatStat(value, language = 'zh') {
  if (value == null || value === '') return '—';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return Math.trunc(number).toLocaleString(language === 'en' ? 'en-US' : 'zh-CN');
}

const PAGE_SIZE_OPTIONS = [10, 20, 50];
const DEFAULT_PAGE_SIZE = 50;

const USER_STAT_CARDS = [
  { key: 'total_users', labelKey: 'admin.usersTotal' },
  { key: 'today_new', labelKey: 'admin.usersTodayNew' },
  { key: 'last_7d_new', labelKey: 'admin.usersLast7dNew' },
  { key: 'admin_count', labelKey: 'admin.usersAdminCount' },
  { key: 'disabled_users', labelKey: 'admin.usersDisabled' },
  { key: 'with_email', labelKey: 'admin.usersWithEmail' },
];

function visiblePageIndexes(current, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, index) => index);
  const picks = new Set([0, totalPages - 1, current, current - 1, current + 1]);
  return [...picks].filter((index) => index >= 0 && index < totalPages).sort((a, b) => a - b);
}

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function formatBalance(value, language = 'zh') {
  return numberValue(value).toLocaleString(language === 'en' ? 'en-US' : 'zh-CN');
}

function formatDate(value, language = 'zh') {
  return formatUserTime(value, {
    timezone: resolveUserTimezone(readCachedUser()),
    language,
    style: 'compact',
  }) || '—';
}

function UserRow({ user, busy, onRoleChange, onEnabledChange, onPoints }) {
  const { t, language } = useTranslation();
  return (
    <tr>
      <td>
        <div className="admin-primary-cell">{user.username || t('admin.noName')}</div>
        {user.account_kind === 'skillpay' && (
          <span className="admin-badge is-channel">{t('admin.channelUser')}</span>
        )}
        <div className="admin-secondary-cell">ID {user.id ?? '—'}</div>
      </td>
      <td>{user.email || '—'}</td>
      <td>
        <span className={`admin-badge ${user.role === 'admin' ? 'is-default' : 'is-muted'}`}>
          {user.role}
        </span>
      </td>
      <td className="admin-number-cell admin-balance-cell">{formatBalance(user.balance, language)}</td>
      <td className="admin-number-cell">{formatBalance(user.total_granted, language)}</td>
      <td>
        <span className={`admin-badge ${user.enabled ? 'is-success' : 'is-danger'}`}>
          {user.enabled ? t('admin.normal') : t('admin.disabled')}
        </span>
      </td>
      <td className="admin-date-cell">{formatDate(user.created_at, language)}</td>
      <td>
        <div className="admin-row-actions admin-user-actions">
          <button type="button" className="btn-secondary admin-small-btn" disabled={busy} onClick={() => onRoleChange(user)}>
            {user.role === 'admin' ? t('admin.setUser') : t('admin.setAdmin')}
          </button>
          <button type="button" className="btn-ghost admin-small-btn" disabled={busy} onClick={() => onEnabledChange(user)}>
            {user.enabled ? t('common.disable') : t('common.enable')}
          </button>
          <button type="button" className="btn-primary admin-small-btn" disabled={busy} onClick={() => onPoints(user)}>
            {t('admin.adjustPoints')}
          </button>
        </div>
      </td>
    </tr>
  );
}

function PointsDialog({
  user,
  delta,
  note,
  saving,
  error,
  onDeltaChange,
  onNoteChange,
  onSubmit,
  onClose,
}) {
  const { t, language } = useTranslation();
  if (!user) return null;
  return (
    <div className="admin-modal-backdrop" role="presentation" onMouseDown={onClose}>
      <section
        className="admin-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="points-dialog-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="admin-modal-head">
          <div>
            <p className="admin-kicker">POINTS ADJUSTMENT</p>
            <h2 id="points-dialog-title">{t('admin.adjustUserPoints')}</h2>
          </div>
          <button type="button" className="btn-ghost" disabled={saving} onClick={onClose}>{t('common.close')}</button>
        </div>
        <p className="admin-modal-user">
          {user.username || t('admin.noName')} · {t('admin.currentBalance')} <strong>{formatBalance(user.balance, language)}</strong>
        </p>
        {error && <div className="auth-error admin-form-error">{error}</div>}
        <form className="admin-points-form" onSubmit={onSubmit}>
          <label className="field-block">
            <span className="field-label">delta</span>
            <input
              className="input"
              type="number"
              step="1"
              value={delta}
              required
              autoFocus
              placeholder={t('admin.deltaHint')}
              onChange={(event) => onDeltaChange(event.target.value)}
            />
            <small className="admin-field-help">{t('admin.deltaExample')}</small>
          </label>
          <label className="field-block">
            <span className="field-label">{t('admin.noteOptional')}</span>
            <textarea
              className="input admin-note-input"
              rows={3}
              value={note}
              placeholder={t('admin.adjustReason')}
              onChange={(event) => onNoteChange(event.target.value)}
            />
          </label>
          <div className="admin-form-actions">
            <button type="button" className="btn-secondary" disabled={saving} onClick={onClose}>{t('common.cancel')}</button>
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving ? t('common.submitting') : t('admin.confirmAdjust')}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}

export default function UsersAdmin() {
  const { t, language } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [query, setQuery] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const [page, setPage] = useState(0);
  const [limit, setLimit] = useState(DEFAULT_PAGE_SIZE);
  const [total, setTotal] = useState(null);
  const [stats, setStats] = useState(null);
  const [jumpInput, setJumpInput] = useState('');
  const [busyId, setBusyId] = useState(null);
  const [notice, setNotice] = useState('');
  const [pointsUser, setPointsUser] = useState(null);
  const [pointsDelta, setPointsDelta] = useState('');
  const [pointsNote, setPointsNote] = useState('');
  const [pointsError, setPointsError] = useState('');
  const [pointsSaving, setPointsSaving] = useState(false);

  const loadUsers = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const data = await adminUsersApi.list({ q: appliedQuery, limit, offset: page * limit });
      const parsed = usersFromResponse(data, t);
      setUsers(parsed.users);
      setTotal(parsed.total);
    } catch (error) {
      setListError(error.message || t('admin.usersLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [appliedQuery, limit, page, t]);

  const loadStats = useCallback(async () => {
    try {
      const data = await adminUsersApi.stats();
      setStats(data && typeof data === 'object' && !Array.isArray(data) ? data : null);
    } catch {
      setStats(null);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user');
        setRole(nextRole);
        setRoleError('');
      })
      .catch((error) => {
        if (cancelled) return;
        setRole(storedRole || 'user');
        setRoleError(error.message || t('admin.roleRefreshFailed'));
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadUsers();
  }, [loadUsers, role, roleLoading]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadStats();
  }, [loadStats, role, roleLoading]);

  useEffect(() => {
    if (total == null) return;
    const lastPage = Math.max(0, Math.ceil(total / limit) - 1);
    if (page > lastPage) setPage(lastPage);
  }, [limit, page, total]);

  useEffect(() => {
    if (!pointsUser) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape' && !pointsSaving) setPointsUser(null);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [pointsSaving, pointsUser]);

  const handleSearch = (event) => {
    event.preventDefault();
    setNotice('');
    setPage(0);
    setAppliedQuery(query.trim());
  };

  const clearSearch = () => {
    setQuery('');
    setPage(0);
    setAppliedQuery('');
  };

  const handlePageSizeChange = (event) => {
    const next = Number(event.target.value);
    setLimit(PAGE_SIZE_OPTIONS.includes(next) ? next : DEFAULT_PAGE_SIZE);
    setPage(0);
  };

  const goToPage = (nextPage) => {
    if (total == null) return;
    const lastPage = Math.max(0, Math.ceil(total / limit) - 1);
    setPage(Math.min(Math.max(0, nextPage), lastPage));
  };

  const handleJump = (event) => {
    event.preventDefault();
    const next = Number(jumpInput);
    if (!Number.isInteger(next) || next < 1) return;
    goToPage(next - 1);
    setJumpInput('');
  };

  const handlePatch = async (user, payload, message) => {
    setBusyId(`patch-${user.id}`);
    setListError('');
    setNotice('');
    try {
      await adminUsersApi.patch(user.id, payload);
      await loadUsers();
      loadStats();
      setNotice(message);
    } catch (error) {
      setListError(error.message || t('admin.userUpdateFailed'));
    } finally {
      setBusyId(null);
    }
  };

  const openPoints = (user) => {
    setPointsUser(user);
    setPointsDelta('');
    setPointsNote('');
    setPointsError('');
  };

  const closePoints = () => {
    if (!pointsSaving) setPointsUser(null);
  };

  const handlePointsSubmit = async (event) => {
    event.preventDefault();
    if (!pointsUser) return;
    const delta = Number(pointsDelta);
    if (!Number.isInteger(delta) || delta === 0) {
      setPointsError(t('admin.deltaInvalid'));
      return;
    }

    setPointsSaving(true);
    setPointsError('');
    try {
      const result = await adminUsersApi.points(pointsUser.id, {
        delta,
        note: pointsNote.trim() || undefined,
      });
      if (result?.ok === false) throw new Error(t('admin.pointsNotApplied'));
      const balance = Number.isFinite(Number(result?.balance))
        ? numberValue(result.balance)
        : null;
      setPointsUser(null);
      setNotice(
        balance == null
          ? t('admin.pointsAdjusted', { name: pointsUser.username || t('admin.noName'), delta: `${delta > 0 ? '+' : ''}${delta}` })
          : t('admin.pointsAdjustedWithBalance', { name: pointsUser.username || t('admin.noName'), delta: `${delta > 0 ? '+' : ''}${delta}`, balance: formatBalance(balance, language) }),
      );
      await loadUsers();
      loadStats();
    } catch (error) {
      setPointsError(error.message || t('admin.pointsAdjustFailed'));
    } finally {
      setPointsSaving(false);
    }
  };

  const paged = total != null;
  const totalPages = paged ? Math.max(1, Math.ceil(total / limit)) : 0;
  const pageIndexes = paged ? visiblePageIndexes(page, totalPages) : [];

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.accessDenied')}</h1>
            <p>{t('admin.adminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">USER DIRECTORY</p>
                <h1 className="page-title">{t('admin.users')}</h1>
                <p className="page-sub">{t('admin.usersSubtitle')}</p>
              </div>
              <button type="button" className="btn-secondary" onClick={() => { loadUsers(); loadStats(); }} disabled={loading}>
                {loading ? t('admin.refreshing') : t('admin.refreshList')}
              </button>
            </header>

            <section className="admin-stats" aria-label={t('admin.usersStats')}>
              {USER_STAT_CARDS.map((card) => (
                <article key={card.key} className="admin-card admin-stat-card">
                  <p className="admin-stat-label">{t(card.labelKey)}</p>
                  <p className="admin-stat-value">{formatStat(stats?.[card.key], language)}</p>
                </article>
              ))}
            </section>

            <form className="admin-toolbar" onSubmit={handleSearch}>
              <label className="admin-search-field">
                <span className="sr-only">{t('admin.searchUser')}</span>
                <input
                  className="input"
                  value={query}
                  placeholder={t('admin.searchUsers')}
                  aria-label={t('admin.searchUsers')}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
              <button type="submit" className="btn-primary">{t('admin.search')}</button>
              {appliedQuery && <button type="button" className="btn-ghost" onClick={clearSearch}>{t('admin.clearFilter')}</button>}
              <span className="admin-toolbar-hint">{appliedQuery ? t('admin.currentFilter', { query: appliedQuery }) : t('admin.recentUsers')}</span>
            </form>

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <section className="admin-panel admin-list-panel" aria-label={t('admin.userList')}>
              <div className="admin-panel-head">
                <div>
                  <h2>{t('admin.userList')}</h2>
                  <p>{t('admin.userListHint')}</p>
                </div>
                <span className="admin-count">{t('admin.userCount', { count: total != null ? total : users.length })}</span>
              </div>
              {loading ? (
                <div className="admin-state">{t('admin.usersLoading')}</div>
              ) : users.length === 0 ? (
                <div className="admin-empty">{t('admin.noUsers')}</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table users-admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.username')}</th>
                        <th>{t('admin.email')}</th>
                        <th>{t('admin.role')}</th>
                        <th>{t('admin.balance')}</th>
                        <th>{t('admin.totalGranted')}</th>
                        <th>{t('admin.status')}</th>
                        <th>{t('admin.createdAt')}</th>
                        <th>{t('admin.actions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {users.map((user) => (
                        <UserRow
                          key={user.id}
                          user={user}
                          busy={busyId != null}
                          onRoleChange={(item) => handlePatch(
                            item,
                            { role: item.role === 'admin' ? 'user' : 'admin' },
                            t('admin.roleChanged', { name: item.username || t('admin.noName'), role: item.role === 'admin' ? 'user' : 'admin' }),
                          )}
                          onEnabledChange={(item) => handlePatch(
                            item,
                            // 后端契约使用 0/1 更新 enabled，列表响应仍归一化为 boolean。
                            { enabled: item.enabled ? 0 : 1 },
                            t(item.enabled ? 'admin.userDisabled' : 'admin.userEnabled', { name: item.username || t('admin.noName') }),
                          )}
                          onPoints={openPoints}
                        />
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {paged && (
                <nav className="admin-pagination" aria-label={t('admin.usersPageInfo', { page: page + 1, pages: totalPages, count: total })}>
                  <span className="admin-pagination-info">
                    {t('admin.usersPageInfo', { page: page + 1, pages: totalPages, count: total })}
                  </span>
                  <div className="admin-pagination-controls">
                    <button
                      type="button"
                      className="admin-page-btn"
                      disabled={page <= 0 || loading}
                      onClick={() => goToPage(page - 1)}
                    >
                      {t('admin.usersPrev')}
                    </button>
                    {pageIndexes.map((index, order) => {
                      const prevIndex = pageIndexes[order - 1];
                      return (
                        <Fragment key={index}>
                          {prevIndex != null && index - prevIndex > 1 && <span className="admin-page-ellipsis">…</span>}
                          <button
                            type="button"
                            className={`admin-page-btn${index === page ? ' is-active' : ''}`}
                            disabled={loading}
                            aria-current={index === page ? 'page' : undefined}
                            onClick={() => goToPage(index)}
                          >
                            {index + 1}
                          </button>
                        </Fragment>
                      );
                    })}
                    <button
                      type="button"
                      className="admin-page-btn"
                      disabled={page >= totalPages - 1 || loading}
                      onClick={() => goToPage(page + 1)}
                    >
                      {t('admin.usersNext')}
                    </button>
                    <form className="admin-page-jump" onSubmit={handleJump}>
                      <label className="sr-only" htmlFor="users-admin-jump">{t('admin.usersJumpTo')}</label>
                      <input
                        id="users-admin-jump"
                        className="input"
                        type="number"
                        min={1}
                        max={totalPages}
                        inputMode="numeric"
                        value={jumpInput}
                        placeholder={String(page + 1)}
                        aria-label={t('admin.usersJumpTo')}
                        onChange={(event) => setJumpInput(event.target.value)}
                      />
                      <button type="submit" className="admin-page-btn" disabled={loading}>{t('admin.usersJump')}</button>
                    </form>
                    <label className="admin-page-size">
                      {t('admin.usersPageSize')}
                      <select value={limit} disabled={loading} onChange={handlePageSizeChange}>
                        {PAGE_SIZE_OPTIONS.map((size) => (
                          <option key={size} value={size}>{size}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                </nav>
              )}
            </section>
          </>
        )}
      </div>

      <PointsDialog
        user={pointsUser}
        delta={pointsDelta}
        note={pointsNote}
        saving={pointsSaving}
        error={pointsError}
        onDeltaChange={setPointsDelta}
        onNoteChange={setPointsNote}
        onSubmit={handlePointsSubmit}
        onClose={closePoints}
      />
    </AppShell>
  );
}

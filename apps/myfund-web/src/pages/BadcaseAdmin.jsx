import { useCallback, useEffect, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import { readCachedUser, screenBadcasesApi, userApi } from '../api/client.js';
import {
  DEFAULT_BADCASE_PAGE_SIZE,
  FAIL_CODES,
  TOOL_SUGGESTIONS,
  failCodeLabel,
  normalizeBadcases,
  rawQueryPreview,
  stageLabel,
} from '../lib/badcaseAdmin.js';
import { useTranslation } from '../lib/i18n.js';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function formatDate(value, language = 'zh') {
  return formatUserTime(value, {
    timezone: resolveUserTimezone(readCachedUser()),
    language,
    style: 'compact',
  }) || '—';
}

function QueryCell({ value }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const preview = rawQueryPreview(value);
  const text = value || '—';

  return (
    <div className="admin-expand-text">
      <span>{expanded || !preview.truncated ? text : preview.text}</span>
      {preview.truncated && (
        <button
          type="button"
          className="admin-expand-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((current) => !current)}
        >
          {expanded ? t('admin.badcasesCollapse') : t('admin.badcasesExpand')}
        </button>
      )}
    </div>
  );
}

function ReviewDialog({
  item,
  note,
  saving,
  error,
  onNoteChange,
  onSubmit,
  onClose,
}) {
  const { t } = useTranslation();
  if (!item) return null;
  return (
    <div className="admin-modal-backdrop" role="presentation" onMouseDown={onClose}>
      <section
        className="admin-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="badcase-review-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="admin-modal-head">
          <div>
            <p className="admin-kicker">REVIEW</p>
            <h2 id="badcase-review-title">{t('admin.badcasesReviewTitle')}</h2>
          </div>
          <button type="button" className="btn-ghost" disabled={saving} onClick={onClose}>
            {t('common.close')}
          </button>
        </div>
        {error && <div className="auth-error admin-form-error">{error}</div>}
        <form className="admin-points-form" onSubmit={onSubmit}>
          <label className="field-block">
            <span className="field-label">{t('admin.badcasesReviewNote')}</span>
            <textarea
              className="input admin-note-input"
              rows={4}
              value={note}
              required
              autoFocus
              placeholder={t('admin.badcasesReviewPlaceholder')}
              onChange={(event) => onNoteChange(event.target.value)}
            />
          </label>
          <div className="admin-form-actions">
            <button type="button" className="btn-secondary" disabled={saving} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving ? t('common.submitting') : t('admin.badcasesMarkReview')}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}

function BadcaseRow({ item, language, busy, onReview }) {
  const { t } = useTranslation();
  return (
    <tr>
      <td className="admin-date-cell">{formatDate(item.created_at, language)}</td>
      <td><span className="admin-code">{item.surface || '—'}</span></td>
      <td>{stageLabel(item.stage)}</td>
      <td>{item.tool || '—'}</td>
      <td>
        <span className="admin-badge is-muted" title={item.fail_code}>
          {failCodeLabel(item.fail_code)}
        </span>
      </td>
      <td><QueryCell value={item.raw_query} /></td>
      <td>
        <div className="admin-expand-text">{item.reason || '—'}</div>
        {item.reviewed && item.review_note ? (
          <div className="admin-row-note admin-review-note">{item.review_note}</div>
        ) : null}
      </td>
      <td>
        <span className={`admin-badge ${item.reviewed ? 'is-success' : 'is-muted'}`}>
          {item.reviewed ? t('admin.badcasesReviewedYes') : t('admin.badcasesReviewedNo')}
        </span>
      </td>
      <td>
        <div className="admin-row-actions">
          <button
            type="button"
            className="btn-primary admin-small-btn"
            disabled={busy || item.reviewed}
            onClick={() => onReview(item)}
          >
            {t('admin.badcasesMarkReview')}
          </button>
        </div>
      </td>
    </tr>
  );
}

export default function BadcaseAdmin() {
  const { t, language } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [notice, setNotice] = useState('');
  const [reviewed, setReviewed] = useState('');
  const [failCode, setFailCode] = useState('');
  const [tool, setTool] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [offset, setOffset] = useState(0);
  const [reviewItem, setReviewItem] = useState(null);
  const [reviewNote, setReviewNote] = useState('');
  const [reviewError, setReviewError] = useState('');
  const [reviewSaving, setReviewSaving] = useState(false);

  const loadItems = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const parsed = normalizeBadcases(await screenBadcasesApi.list({
        reviewed: reviewed === '' ? undefined : reviewed,
        fail_code: failCode || undefined,
        tool: tool || undefined,
        from: from || undefined,
        to: to || undefined,
        limit: DEFAULT_BADCASE_PAGE_SIZE,
        offset,
      }), t);
      setItems(parsed.items);
      setTotal(parsed.total);
    } catch (error) {
      setItems([]);
      setTotal(0);
      setListError(error.message || t('admin.badcasesLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [failCode, from, offset, reviewed, t, to, tool]);

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        setRole(remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user'));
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
    return () => { cancelled = true; };
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadItems();
  }, [loadItems, role, roleLoading]);

  useEffect(() => {
    if (!reviewItem) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape' && !reviewSaving) setReviewItem(null);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [reviewItem, reviewSaving]);

  const changeFilter = (setter) => (event) => {
    setter(event.target.value);
    setOffset(0);
    setNotice('');
  };

  const openReview = (item) => {
    setReviewItem(item);
    setReviewNote('');
    setReviewError('');
  };

  const closeReview = () => {
    if (!reviewSaving) setReviewItem(null);
  };

  const handleReviewSubmit = async (event) => {
    event.preventDefault();
    if (!reviewItem) return;
    const note = reviewNote.trim();
    if (!note) {
      setReviewError(t('admin.badcasesReviewRequired'));
      return;
    }
    setReviewSaving(true);
    setReviewError('');
    try {
      await screenBadcasesApi.review(reviewItem.id, note);
      setReviewItem(null);
      setNotice(t('admin.badcasesReviewSaved'));
      await loadItems();
    } catch (error) {
      setReviewError(error.message || t('admin.badcasesReviewFailed'));
    } finally {
      setReviewSaving(false);
    }
  };

  const hasPrev = offset > 0;
  const hasNext = offset + DEFAULT_BADCASE_PAGE_SIZE < total;

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.badcasesAccessDenied')}</h1>
            <p>{t('admin.badcasesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">BADCASES</p>
                <h1 className="page-title">{t('admin.badcases')}</h1>
                <p className="page-sub">{t('admin.badcasesSubtitle')}</p>
              </div>
            </header>

            <form className="admin-toolbar admin-badcase-toolbar" onSubmit={(event) => event.preventDefault()}>
              <label className="admin-filter-field">
                <span>{t('admin.badcasesReviewedFilter')}</span>
                <select value={reviewed} onChange={changeFilter(setReviewed)}>
                  <option value="">{t('admin.badcasesReviewedAll')}</option>
                  <option value="false">{t('admin.badcasesReviewedNo')}</option>
                  <option value="true">{t('admin.badcasesReviewedYes')}</option>
                </select>
              </label>
              <label className="admin-filter-field">
                <span>{t('admin.badcasesFailCode')}</span>
                <select value={failCode} onChange={changeFilter(setFailCode)}>
                  <option value="">{t('admin.badcasesAllFailCodes')}</option>
                  {FAIL_CODES.map((code) => (
                    <option key={code} value={code}>{failCodeLabel(code)}</option>
                  ))}
                </select>
              </label>
              <label className="admin-filter-field">
                <span>{t('admin.badcasesTool')}</span>
                <input
                  className="input"
                  list="badcase-tool-options"
                  value={tool}
                  placeholder={t('admin.badcasesToolPlaceholder')}
                  onChange={changeFilter(setTool)}
                />
                <datalist id="badcase-tool-options">
                  {TOOL_SUGGESTIONS.map((name) => (
                    <option key={name} value={name} />
                  ))}
                </datalist>
              </label>
              <label className="admin-filter-field">
                <span>{t('admin.badcasesFrom')}</span>
                <input type="date" className="input" value={from} onChange={changeFilter(setFrom)} />
              </label>
              <label className="admin-filter-field">
                <span>{t('admin.badcasesTo')}</span>
                <input type="date" className="input" value={to} onChange={changeFilter(setTo)} />
              </label>
            </form>

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <section className="admin-panel admin-list-panel" aria-label={t('admin.badcasesList')}>
              <div className="admin-panel-head">
                <div>
                  <h2>{t('admin.badcasesList')}</h2>
                </div>
                <span className="admin-count">{t('admin.badcasesPageInfo', { count: total })}</span>
              </div>
              {loading ? (
                <div className="admin-state">{t('admin.badcasesLoading')}</div>
              ) : items.length === 0 ? (
                <div className="admin-empty">{t('admin.badcasesEmpty')}</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table badcases-admin-table" data-testid="badcases-admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.badcasesTime')}</th>
                        <th>{t('admin.badcasesSurface')}</th>
                        <th>{t('admin.badcasesStage')}</th>
                        <th>{t('admin.badcasesTool')}</th>
                        <th>{t('admin.badcasesFailCode')}</th>
                        <th>{t('admin.badcasesQuery')}</th>
                        <th>{t('admin.badcasesReason')}</th>
                        <th>{t('admin.badcasesReviewed')}</th>
                        <th>{t('admin.actions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((item) => (
                        <BadcaseRow
                          key={item.id}
                          item={item}
                          language={language}
                          busy={reviewSaving}
                          onReview={openReview}
                        />
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <nav className="admin-pagination" aria-label={t('admin.badcasesList')}>
                <span className="admin-pagination-info">
                  {t('admin.badcasesPageInfo', { count: total })}
                </span>
                <div className="admin-pagination-controls">
                  <button
                    type="button"
                    className="admin-page-btn"
                    disabled={!hasPrev || loading}
                    onClick={() => setOffset(Math.max(0, offset - DEFAULT_BADCASE_PAGE_SIZE))}
                  >
                    {t('admin.badcasesPrev')}
                  </button>
                  <button
                    type="button"
                    className="admin-page-btn"
                    disabled={!hasNext || loading}
                    onClick={() => setOffset(offset + DEFAULT_BADCASE_PAGE_SIZE)}
                  >
                    {t('admin.badcasesNext')}
                  </button>
                </div>
              </nav>
            </section>
          </>
        )}
      </div>

      <ReviewDialog
        item={reviewItem}
        note={reviewNote}
        saving={reviewSaving}
        error={reviewError}
        onNoteChange={setReviewNote}
        onSubmit={handleReviewSubmit}
        onClose={closeReview}
      />
    </AppShell>
  );
}

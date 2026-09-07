import { useCallback, useEffect, useMemo, useState } from 'react';
import { factorsApi, readCachedUser, userApi } from '../api/client.js';
import AppShell from '../components/AppShell.jsx';
import {
  factorCategories,
  factorDescriptionPreview,
  filterFactors,
  normalizeFactors,
} from '../lib/factorsAdmin.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';
import '../styles/factors-admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function IconNote() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
      <circle cx="8" cy="8" r="5.7" />
      <path d="M8 7.2v3.4M8 4.8h.01" strokeLinecap="round" />
    </svg>
  );
}

function FactorDescription({ value }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const preview = factorDescriptionPreview(value);

  return (
    <div className="factor-description">
      <span>{expanded || !preview.truncated ? value : preview.text}</span>
      {preview.truncated && (
        <button
          type="button"
          className="factor-description-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((current) => !current)}
        >
          {expanded ? t('admin.factorCollapse') : t('admin.factorExpand')}
        </button>
      )}
    </div>
  );
}

function FactorSourceBadges({ factor }) {
  const { t } = useTranslation();
  if (!factor.sources.length) return <span className="factor-placeholder">—</span>;
  return (
    <div className="factor-source-list">
      {factor.sources.map((source) => {
        const primary = source === factor.source;
        return (
          <span
            key={source}
            className={`factor-source-badge${primary ? ' is-primary' : ' is-fallback'}`}
          >
            {source} · {primary ? t('admin.factorPrimarySource') : t('admin.factorFallbackSource')}
          </span>
        );
      })}
    </div>
  );
}

function FactorRow({ factor }) {
  const { t } = useTranslation();
  return (
    <tr>
      <td data-label={t('admin.factorName')}>
        <div className="factor-name">{factor.display_name || '—'}</div>
        <code className="factor-key">#{factor.factor_key}</code>
      </td>
      <td data-label={t('admin.factorDescription')}>
        <FactorDescription value={factor.description || '—'} />
      </td>
      <td data-label={t('admin.factorUsage')}>
        <FactorDescription value={factor.usage_plain || '—'} />
      </td>
      <td data-label={t('admin.factorSource')}>
        <FactorSourceBadges factor={factor} />
      </td>
      <td data-label={t('admin.factorCategory')}>
        <span className="factor-category">{factor.category || '—'}</span>
        {factor.factor_type && factor.factor_type !== factor.category && (
          <small className="factor-type">{factor.factor_type}</small>
        )}
      </td>
      <td data-label={t('admin.factorMethodology')}>
        {factor.methodology_note ? (
          <span
            className="factor-note-trigger"
            tabIndex="0"
            title={factor.methodology_note}
            aria-label={`${t('admin.factorMethodology')}: ${factor.methodology_note}`}
          >
            <IconNote />
            {t('admin.factorMethodologyView')}
          </span>
        ) : (
          <span className="factor-placeholder">—</span>
        )}
      </td>
      <td data-label={t('admin.factorAvailability')}>
        <span className={`admin-badge ${factor.enabled ? 'is-success' : 'is-muted'}`}>
          {factor.enabled ? t('admin.factorEnabled') : t('admin.factorDisabled')}
        </span>
      </td>
      <td data-label={t('admin.factorAsOf')}>
        <span className="admin-date-cell">{factor.as_of || '—'}</span>
      </td>
    </tr>
  );
}

export default function FactorsAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [query, setQuery] = useState('');
  const [source, setSource] = useState('');
  const [type, setType] = useState('');

  const loadFactors = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      setItems(normalizeFactors(await factorsApi.list(), t));
    } catch (error) {
      setItems([]);
      setListError(error.message || t('admin.factorsLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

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
    if (!roleLoading && role === 'admin') loadFactors();
  }, [loadFactors, role, roleLoading]);

  const categories = useMemo(() => factorCategories(items), [items]);
  const filteredItems = useMemo(
    () => filterFactors(items, { query, source, type }),
    [items, query, source, type],
  );
  const hasFilters = Boolean(query || source || type);
  const clearFilters = () => {
    setQuery('');
    setSource('');
    setType('');
  };

  return (
    <AppShell>
      <div className="admin-page factors-admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.factorsAccessDenied')}</h1>
            <p>{t('admin.factorsAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head factors-page-head">
              <div>
                <p className="admin-kicker">FACTOR CATALOG</p>
                <h1 className="page-title">{t('admin.factors')}</h1>
                <p className="page-sub">{t('admin.factorsSubtitle')}</p>
              </div>
            </header>

            <section className="admin-panel factors-panel" aria-label={t('admin.factorCatalog')}>
              <div className="admin-panel-head factors-panel-head">
                <div>
                  <h2>{t('admin.factorCatalog')}</h2>
                  <p>{t('admin.factorCatalogHint')}</p>
                </div>
                <span className="admin-count">
                  {t('admin.factorCount', { shown: filteredItems.length, total: items.length })}
                </span>
              </div>

              <div className="factor-toolbar" role="search">
                <label className="factor-search">
                  <span className="sr-only">{t('admin.factorSearch')}</span>
                  <input
                    className="input"
                    type="search"
                    value={query}
                    placeholder={t('admin.factorSearchPlaceholder')}
                    onChange={(event) => setQuery(event.target.value)}
                  />
                </label>
                <label className="factor-filter">
                  <span>{t('admin.factorSourceFilter')}</span>
                  <select value={source} onChange={(event) => setSource(event.target.value)}>
                    <option value="">{t('admin.factorAllSources')}</option>
                    <option value="tushare">tushare</option>
                    <option value="local">local</option>
                  </select>
                </label>
                <label className="factor-filter">
                  <span>{t('admin.factorCategoryFilter')}</span>
                  <select value={type} onChange={(event) => setType(event.target.value)}>
                    <option value="">{t('admin.factorAllCategories')}</option>
                    {categories.map((category) => (
                      <option key={category} value={category}>{category}</option>
                    ))}
                  </select>
                </label>
                {hasFilters && (
                  <button type="button" className="btn-ghost factor-clear" onClick={clearFilters}>
                    {t('admin.clearFilter')}
                  </button>
                )}
              </div>

              {listError ? (
                <div className="factor-state factor-error-state" role="alert">
                  <strong>{t('admin.factorsLoadFailed')}</strong>
                  <p>{listError}</p>
                  <button type="button" className="btn-secondary" onClick={loadFactors}>
                    {t('common.retry')}
                  </button>
                </div>
              ) : loading ? (
                <div className="admin-state" role="status">{t('admin.factorsLoading')}</div>
              ) : filteredItems.length === 0 ? (
                <div className="admin-empty factor-state" data-testid="factors-empty-state">
                  <p>{hasFilters ? t('admin.factorNoMatches') : t('admin.factorEmpty')}</p>
                  {hasFilters && (
                    <button type="button" className="btn-ghost" onClick={clearFilters}>
                      {t('admin.clearFilter')}
                    </button>
                  )}
                </div>
              ) : (
                <div className="admin-table-wrap factors-table-wrap">
                  <table className="admin-table factors-table" data-testid="factors-admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.factorName')}</th>
                        <th>{t('admin.factorDescription')}</th>
                        <th>{t('admin.factorUsage')}</th>
                        <th>{t('admin.factorSource')}</th>
                        <th>{t('admin.factorCategory')}</th>
                        <th>{t('admin.factorMethodology')}</th>
                        <th>{t('admin.factorAvailability')}</th>
                        <th>{t('admin.factorAsOf')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredItems.map((factor) => (
                        <FactorRow key={factor.factor_key} factor={factor} />
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </AppShell>
  );
}

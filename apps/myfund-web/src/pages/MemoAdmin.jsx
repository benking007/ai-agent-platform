import { useCallback, useEffect, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import { mybotMemoAdminApi, readCachedUser, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

function storedRole() {
  const role = readCachedUser()?.role;
  return role === 'admin' || role === 'user' ? role : null;
}

function numberOr(value, fallback) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

export default function MemoAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(storedRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [doc, setDoc] = useState(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [globalLimit, setGlobalLimit] = useState('50');
  const [globalCap, setGlobalCap] = useState('2000');
  const [botId, setBotId] = useState('');
  const [botLimit, setBotLimit] = useState('50');
  const [botCap, setBotCap] = useState('2000');

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    mybotMemoAdminApi.get()
      .then((data) => {
        setDoc(data);
        setGlobalLimit(String(data?.global?.inject_limit ?? data?.defaults?.inject_limit ?? 50));
        setGlobalCap(String(data?.global?.char_cap ?? data?.defaults?.char_cap ?? 2000));
      })
      .catch((err) => setError(err.message || t('admin.memoLoadFailed')))
      .finally(() => setLoading(false));
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    userApi.me()
      .then((user) => {
        if (!cancelled) setRole(user.role === 'admin' ? 'admin' : 'user');
      })
      .catch(() => {
        if (!cancelled) setRole(storedRole() || 'user');
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (role === 'admin') load();
  }, [role, load]);

  async function save(scope) {
    setSaving(true);
    setError('');
    setNotice('');
    const payload = scope === 'global'
      ? {
        scope: 'global',
        inject_limit: numberOr(globalLimit, 50),
        char_cap: numberOr(globalCap, 2000),
      }
      : {
        scope: 'bot',
        bot_id: numberOr(botId, 0),
        inject_limit: numberOr(botLimit, 50),
        char_cap: numberOr(botCap, 2000),
      };
    try {
      const saved = await mybotMemoAdminApi.save(payload);
      setDoc(saved.config || saved);
      setNotice(t('admin.memoSaved'));
    } catch (err) {
      setError(err.message || t('admin.memoSaveFailed'));
    } finally {
      setSaving(false);
    }
  }

  async function clearBot(id) {
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const saved = await mybotMemoAdminApi.removeBot(id);
      setDoc(saved.config || doc);
      setNotice(t('admin.memoSaved'));
    } catch (err) {
      setError(err.message || t('admin.memoSaveFailed'));
    } finally {
      setSaving(false);
    }
  }

  const bounds = doc?.bounds || {};
  const bots = Array.isArray(doc?.bots) ? doc.bots : [];

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.memoAccessDenied')}</h1>
            <p>{t('admin.memoAdminOnly')}</p>
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">MYBOT MEMO</p>
                <h1 className="page-title">{t('admin.memoTitle')}</h1>
                <p className="page-sub">{t('admin.memoSubtitle')}</p>
              </div>
              <button type="button" className="btn-secondary" onClick={load} disabled={loading || saving}>
                {t('common.refresh')}
              </button>
            </header>
            {error ? <div className="chat-gate-banner settings-admin-banner is-error">{error}</div> : null}
            {notice ? <div className="chat-gate-banner settings-admin-banner">{notice}</div> : null}
            {loading && !doc ? <div className="admin-state" role="status">{t('admin.memoLoading')}</div> : null}
            {doc ? (
              <>
                <section className="admin-panel">
                  <h2>{t('admin.memoGlobalTitle')}</h2>
                  <p className="page-sub">{t('admin.memoHint')}</p>
                  <label className="chat-gate-field">
                    <span className="field-label">{t('admin.memoInjectLimit')}</span>
                    <input
                      className="input"
                      type="number"
                      min={bounds.inject_limit?.min ?? 1}
                      max={bounds.inject_limit?.max ?? 500}
                      value={globalLimit}
                      onChange={(event) => setGlobalLimit(event.target.value)}
                    />
                  </label>
                  <label className="chat-gate-field">
                    <span className="field-label">{t('admin.memoCharCap')}</span>
                    <input
                      className="input"
                      type="number"
                      min={bounds.char_cap?.min ?? 1}
                      max={bounds.char_cap?.max ?? 50000}
                      value={globalCap}
                      onChange={(event) => setGlobalCap(event.target.value)}
                    />
                  </label>
                  <button type="button" className="btn-primary" disabled={saving} onClick={() => save('global')}>
                    {t('admin.memoSave')}
                  </button>
                </section>
                <section className="admin-panel">
                  <h2>{t('admin.memoBotTitle')}</h2>
                  <label className="chat-gate-field">
                    <span className="field-label">{t('admin.memoBotId')}</span>
                    <input
                      className="input"
                      type="number"
                      min="1"
                      value={botId}
                      onChange={(event) => setBotId(event.target.value)}
                    />
                  </label>
                  <label className="chat-gate-field">
                    <span className="field-label">{t('admin.memoInjectLimit')}</span>
                    <input
                      className="input"
                      type="number"
                      value={botLimit}
                      onChange={(event) => setBotLimit(event.target.value)}
                    />
                  </label>
                  <label className="chat-gate-field">
                    <span className="field-label">{t('admin.memoCharCap')}</span>
                    <input
                      className="input"
                      type="number"
                      value={botCap}
                      onChange={(event) => setBotCap(event.target.value)}
                    />
                  </label>
                  <button type="button" className="btn-primary" disabled={saving} onClick={() => save('bot')}>
                    {t('admin.memoSaveBot')}
                  </button>
                  {bots.length === 0 ? <p>{t('admin.memoEmptyBots')}</p> : (
                    <ul>
                      {bots.map((item) => (
                        <li key={item.bot_id}>
                          bot {item.bot_id} · N {item.inject_limit} · {item.char_cap}
                          <button type="button" disabled={saving} onClick={() => clearBot(item.bot_id)}>
                            {t('admin.memoClear')}
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              </>
            ) : null}
          </>
        )}
      </div>
    </AppShell>
  );
}

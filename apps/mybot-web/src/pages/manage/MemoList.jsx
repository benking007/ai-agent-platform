import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import { memoLoadNearlyFull } from '../../lib/memoPreview.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

function sourceLabel(source, t) {
  const key = String(source || '').trim().toLowerCase();
  if (key === 'manual') return t('memo.sourceManual');
  if (!key || key === 'agent') return t('memo.sourceAgent');
  return key;
}

function whenLabel(item) {
  const clock = String(item?.when_at || item?.when_text || '').trim();
  const who = String(item?.who || '').trim();
  if (who && clock) return `${who} · ${clock}`;
  return who || clock;
}

function injectionLabel(kind, t) {
  if (kind === 'selected') return t('memo.selected');
  if (kind === 'expired') return t('memo.expired');
  return t('memo.dropped');
}

export default function MemoList() {
  const { t } = useTranslation();
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [items, setItems] = useState([]);
  const [preview, setPreview] = useState(null);
  const [includeExpired, setIncludeExpired] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [pendingId, setPendingId] = useState(null);
  const [confirmId, setConfirmId] = useState(null);
  const [drawerOpen, setDrawerOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    mybotsApi.list()
      .then((data) => {
        if (!cancelled) setBots(data.bots || []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!botId) return undefined;
    let cancelled = false;
    setLoading(true);
    mybotsApi.memos(botId, { includeExpired })
      .then((data) => {
        if (cancelled) return;
        setItems(Array.isArray(data?.items) ? data.items : []);
        setPreview(data?.preview || null);
        setError('');
        setConfirmId(null);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('chat.loadFailed'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, includeExpired, t]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  async function remove(item) {
    if (!item || pendingId != null) return;
    setPendingId(item.id);
    setError('');
    try {
      await mybotsApi.deleteMemo(botId, item.id);
      const data = await mybotsApi.memos(botId, { includeExpired });
      setItems(Array.isArray(data?.items) ? data.items : []);
      setPreview(data?.preview || null);
      setConfirmId(null);
    } catch (err) {
      setError(err.message || t('memo.deleteFailed'));
    } finally {
      setPendingId(null);
    }
  }

  const charCount = Number(preview?.char_count) || 0;
  const charCap = Number(preview?.char_cap) || 0;
  const injectLimit = Number(preview?.inject_limit) || 0;
  const selectedCount = Array.isArray(preview?.selected_ids) ? preview.selected_ids.length : 0;
  const nearlyFull = memoLoadNearlyFull(preview);

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title={t('manage.memos')}
      backTo={`/${botId}/manage`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <div className="memo-toolbar">
        <label className="memo-expired-toggle">
          <input
            type="checkbox"
            checked={includeExpired}
            onChange={(event) => setIncludeExpired(event.target.checked)}
          />
          <span>{t('memo.includeExpired')}</span>
        </label>
      </div>
      <section className="memo-preview" aria-label={t('memo.previewLabel')}>
        <p className="memo-preview-count">
          {t('memo.previewCount', { count: charCount, cap: charCap })}
        </p>
        <p className="memo-preview-meta">
          {t('memo.previewMeta', { selected: selectedCount, limit: injectLimit })}
          {preview?.empty ? t('memo.previewEmpty') : ''}
        </p>
        {nearlyFull ? (
          <p className="memo-preview-warn" role="status">
            {t('memo.nearlyFull')}
          </p>
        ) : null}
      </section>
      <p className="manage-muted memo-hint">{t('memo.hint')}</p>
      {error ? <p className="error">{error}</p> : null}
      {loading ? <p className="manage-muted">{t('manage.loading')}</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="manage-placeholder">
          <p>{t('memo.emptyTitle')}</p>
          <p className="manage-muted">{t('memo.emptyHint')}</p>
        </div>
      ) : null}
      <ul className="memo-list">
        {items.map((item) => {
          const when = whenLabel(item);
          const kind = item.injection || 'dropped';
          return (
            <li key={item.id} className={`memo-row is-${kind}`}>
              <div className="memo-copy">
                <div className="memo-title">
                  {item.what || t('memo.untitled')}
                  <span className={`memo-flag is-${kind}`}>{injectionLabel(kind, t)}</span>
                </div>
                {when ? <div className="memo-when">{when}</div> : null}
                <div className="memo-meta">
                  {sourceLabel(item.source, t)}
                  {item.created_at ? ` · ${item.created_at}` : ''}
                </div>
              </div>
              {confirmId === item.id ? (
                <div className="memo-confirm">
                  <button
                    type="button"
                    className="memo-delete"
                    disabled={pendingId === item.id}
                    onClick={() => remove(item)}
                  >
                    {t('memo.confirmDelete')}
                  </button>
                  <button
                    type="button"
                    className="memo-cancel"
                    disabled={pendingId === item.id}
                    onClick={() => setConfirmId(null)}
                  >
                    {t('chat.cancel')}
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className="memo-delete"
                  disabled={pendingId === item.id}
                  onClick={() => setConfirmId(item.id)}
                >
                  {t('memo.delete')}
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </ManageScaffold>
  );
}

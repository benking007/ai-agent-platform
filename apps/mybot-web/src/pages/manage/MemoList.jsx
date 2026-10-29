import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import { memoLoadNearlyFull } from '../../lib/memoPreview.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

const SOURCE_LABELS = {
  agent: '对话',
  manual: '手动',
};

function sourceLabel(source) {
  const key = String(source || '').trim().toLowerCase();
  return SOURCE_LABELS[key] || key || '对话';
}

function whenLabel(item) {
  const clock = String(item?.when_at || item?.when_text || '').trim();
  const who = String(item?.who || '').trim();
  if (who && clock) return `${who} · ${clock}`;
  return who || clock;
}

function injectionLabel(kind) {
  if (kind === 'selected') return '入选';
  if (kind === 'expired') return '已过期';
  return '挤出';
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
        if (!cancelled) setError(err.message || '加载失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, includeExpired]);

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
      setError(err.message || '删除失败');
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
          <span>含已过期</span>
        </label>
      </div>
      <section className="memo-preview" aria-label="注入预估">
        <p className="memo-preview-count">
          聊天时预计自动载入 {charCount} / {charCap} 字符
        </p>
        <p className="memo-preview-meta">
          入选 {selectedCount} 条 · 上限 {injectLimit} 条
          {preview?.empty ? ' · 这次聊天不会自动载入' : ''}
        </p>
        {nearlyFull ? (
          <p className="memo-preview-warn" role="status">
            快塞不下了哟，主人可以整理下我的记忆库
          </p>
        ) : null}
      </section>
      <p className="manage-muted memo-hint">这里不能新建或修改。要记下或改正，请在聊天里说。</p>
      {error ? <p className="error">{error}</p> : null}
      {loading ? <p className="manage-muted">加载中…</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="manage-placeholder">
          <p>还没有便签</p>
          <p className="manage-muted">在聊天里说，例如「记住我不喝咖啡」。</p>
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
                  {item.what || '未命名便签'}
                  <span className={`memo-flag is-${kind}`}>{injectionLabel(kind)}</span>
                </div>
                {when ? <div className="memo-when">{when}</div> : null}
                <div className="memo-meta">
                  {sourceLabel(item.source)}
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
                    确认删除
                  </button>
                  <button
                    type="button"
                    className="memo-cancel"
                    disabled={pendingId === item.id}
                    onClick={() => setConfirmId(null)}
                  >
                    取消
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className="memo-delete"
                  disabled={pendingId === item.id}
                  onClick={() => setConfirmId(item.id)}
                >
                  删除
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </ManageScaffold>
  );
}

import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import { BotMarkdown } from '../../lib/markdown.jsx';
import { groupLibraryByDay } from '../../lib/libraryDays.js';
import ManageScaffold from './ManageScaffold.jsx';

const KIND_LABELS = {
  image: '图片',
  file: '文件',
  doc: '文档',
  link: '链接',
};

function kindLabel(kind) {
  return KIND_LABELS[String(kind || '')] || '资料';
}

export default function LibraryList() {
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selectedId, setSelectedId] = useState(null);
  const [preview, setPreview] = useState(null);
  const [previewError, setPreviewError] = useState('');
  const [imageUrl, setImageUrl] = useState('');
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [wide, setWide] = useState(() => (
    typeof window !== 'undefined' ? window.matchMedia('(min-width: 880px)').matches : false
  ));

  useEffect(() => {
    const media = window.matchMedia('(min-width: 880px)');
    const sync = () => setWide(media.matches);
    sync();
    media.addEventListener('change', sync);
    return () => media.removeEventListener('change', sync);
  }, []);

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
    mybotsApi.library(botId)
      .then((data) => {
        if (cancelled) return;
        setItems(Array.isArray(data?.items) ? data.items : []);
        setError('');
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
  }, [botId]);

  useEffect(() => {
    if (!botId || selectedId == null) {
      setPreview(null);
      setPreviewError('');
      return undefined;
    }
    let cancelled = false;
    setPreviewError('');
    mybotsApi.libraryItem(botId, selectedId)
      .then((data) => {
        if (!cancelled) setPreview(data);
      })
      .catch((err) => {
        if (!cancelled) {
          setPreview(null);
          setPreviewError(err.message || '预览失败');
        }
      });
    return () => {
      cancelled = true;
    };
  }, [botId, selectedId]);

  useEffect(() => {
    if (!botId || !preview || preview.preview?.type !== 'image') {
      setImageUrl('');
      return undefined;
    }
    let cancelled = false;
    let url = '';
    mybotsApi.libraryFile(botId, preview.id)
      .then((blob) => {
        if (cancelled) return;
        url = URL.createObjectURL(blob);
        setImageUrl(url);
      })
      .catch((err) => {
        if (!cancelled) setPreviewError(err.message || '图片加载失败');
      });
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [botId, preview]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  const groups = groupLibraryByDay(items);
  const showPreview = selectedId != null;
  const mobilePreview = showPreview && !wide;

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title="资料库"
      backTo={mobilePreview ? undefined : `/${botId}/manage`}
      onBack={mobilePreview ? () => setSelectedId(null) : undefined}
      narrow={!showPreview || !wide}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <div className={`expert-layout library-layout${showPreview ? ' has-thread' : ''}`}>
        {mobilePreview ? null : (
          <div className="expert-list-pane">
            {loading ? <p className="manage-muted">加载中…</p> : null}
            {error ? <p className="error">{error}</p> : null}
            {!loading && !error && items.length === 0 ? (
              <div className="manage-placeholder">
                <p>还没有资料</p>
                <p className="manage-muted">在对话里上传图片或文件，会出现在这里。</p>
              </div>
            ) : null}
            {groups.map((group) => (
              <section key={group.label} className="library-group">
                <h2 className="library-day">{group.label}</h2>
                <ul className="expert-list">
                  {group.items.map((item) => (
                    <li key={item.id}>
                      <button
                        type="button"
                        className={`expert-list-item${item.id === selectedId ? ' active' : ''}`}
                        onClick={() => setSelectedId(item.id)}
                      >
                        <span className="expert-list-copy">
                          <span className="expert-list-title">{item.title || '未命名'}</span>
                          <span className="expert-list-status">{kindLabel(item.kind)}</span>
                        </span>
                        <span className="manage-row-chevron" aria-hidden="true">›</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        )}
        {showPreview ? (
          <div className="expert-thread-pane library-preview">
            {previewError ? <p className="error">{previewError}</p> : null}
            {!preview && !previewError ? <p className="manage-muted">加载预览…</p> : null}
            {preview ? (
              <>
                <h2 className="library-preview-title">{preview.title || '未命名'}</h2>
                <p className="library-preview-meta">{kindLabel(preview.kind)}</p>
                {preview.preview?.type === 'image' && imageUrl ? (
                  <img src={imageUrl} alt={preview.title || '图片'} />
                ) : null}
                {preview.preview?.type === 'text' ? (
                  <div className="library-preview-text">
                    <BotMarkdown text={preview.preview.text || ''} />
                  </div>
                ) : null}
                {preview.preview?.type === 'link' ? (
                  <p>
                    <a href={preview.url || preview.preview.url} target="_blank" rel="noreferrer">
                      {preview.url || preview.preview.url}
                    </a>
                  </p>
                ) : null}
                {preview.preview?.type === 'binary' || preview.preview?.type === 'missing' ? (
                  <p className="manage-muted">{preview.preview.text || preview.title}</p>
                ) : null}
              </>
            ) : null}
          </div>
        ) : null}
      </div>
    </ManageScaffold>
  );
}

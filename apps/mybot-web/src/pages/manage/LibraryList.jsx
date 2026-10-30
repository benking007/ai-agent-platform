import ErrorNotice from '../../components/ErrorNotice.jsx';
import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { mybotsApi } from '../../api.js';
import { readBotPageDocument } from '../../lib/botPageShares.js';
import { groupLibraryByDay, libraryHoverTime } from '../../lib/libraryDays.js';
import {
  libraryOpenMode,
  libraryRowTitle,
  libraryRowType,
} from '../../lib/libraryPresentation.js';
import LibraryGlyph from './LibraryGlyph.jsx';
import LibraryHoverCard from './LibraryHoverCard.jsx';
import LibraryViewer from './LibraryViewers.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

function placeHoverCard(target, type) {
  const rect = target.getBoundingClientRect();
  const width = 280;
  const height = type === 'image' ? 320 : 156;
  let left = rect.left;
  if (left + width > window.innerWidth - 12) left = window.innerWidth - width - 12;
  if (left < 12) left = 12;
  let top = rect.top - height - 8;
  if (top < 8) top = Math.min(rect.bottom + 8, window.innerHeight - height - 8);
  return { top, left };
}

export default function LibraryList() {
  const { t } = useTranslation();
  const { id: botId } = useParams();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [thumbs, setThumbs] = useState({});
  const [thumbFailed, setThumbFailed] = useState({});
  const [hover, setHover] = useState(null);
  const [viewer, setViewer] = useState(null);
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
    if (!botId) return undefined;
    let cancelled = false;
    setLoading(true);
    setViewer(null);
    setHover(null);
    mybotsApi.library(botId)
      .then((data) => {
        if (cancelled) return;
        setItems(Array.isArray(data?.items) ? data.items : []);
        setError('');
      })
      .catch((err) => {
        if (!cancelled) setError(err);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, t, loadAttempt]);

  useEffect(() => {
    if (!botId) return undefined;
    let cancelled = false;
    const images = items.filter((item) => libraryRowType(item) === 'image');
    if (!images.length) {
      setThumbs({});
      setThumbFailed({});
      return undefined;
    }
    Promise.all(images.map(async (item) => {
      try {
        const blob = await mybotsApi.libraryFile(botId, item.id);
        const url = URL.createObjectURL(blob);
        return { id: item.id, url, failed: false };
      } catch {
        return { id: item.id, url: '', failed: true };
      }
    })).then((rows) => {
      if (cancelled) {
        rows.forEach((row) => {
          if (row.url) URL.revokeObjectURL(row.url);
        });
        return;
      }
      const next = {};
      const failed = {};
      rows.forEach((row) => {
        if (row.url) next[row.id] = row.url;
        if (row.failed) failed[row.id] = true;
      });
      setThumbs(next);
      setThumbFailed(failed);
    });
    return () => {
      cancelled = true;
      setThumbs((current) => {
        Object.values(current).forEach((url) => URL.revokeObjectURL(url));
        return {};
      });
    };
  }, [botId, items]);

  useEffect(() => {
    if (!viewer || viewer.mode === 'web') return undefined;
    let cancelled = false;
    let url = '';
    const { mode, item } = viewer;
    const apply = (patch) => {
      if (cancelled) return;
      setViewer((current) => (
        current && current.item.id === item.id && current.mode === mode
          ? { ...current, ...patch }
          : current
      ));
    };
    if (mode === 'markdown' || libraryRowType(item) === 'text') {
      readBotPageDocument(botId, item.id)
        .then((text) => apply({ loading: false, text, error: '' }))
        .catch((err) => apply({ loading: false, error: err, text: '' }));
    } else if (mode === 'text') {
      mybotsApi.libraryItem(botId, item.id)
        .then((data) => {
          const preview = data?.preview || {};
          apply({
            loading: false,
            text: preview.type === 'missing' ? '' : (preview.text || ''),
            error: preview.type === 'missing' ? (preview.text || t('library.missing')) : '',
          });
        })
        .catch((err) => apply({ loading: false, error: err, text: '' }));
    } else {
      mybotsApi.libraryFile(botId, item.id)
        .then((blob) => {
          if (cancelled) return;
          const typed = mode === 'pdf'
            ? new Blob([blob], { type: 'application/pdf' })
            : blob;
          url = URL.createObjectURL(typed);
          apply({ loading: false, blobUrl: url, blob: typed, error: '' });
        })
        .catch((err) => apply({ loading: false, error: err }));
    }
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [botId, viewer?.mode, viewer?.item?.id, viewer?.attempt, t]);

  useEffect(() => {
    if (!viewer) return undefined;
    const onKey = (event) => {
      if (event.key === 'Escape' && !event.defaultPrevented) setViewer(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [viewer]);

  function openItem(item) {
    const type = libraryRowType(item);
    const mode = libraryOpenMode(type);
    setHover(null);
    setViewer({
      mode,
      rowType: type,
      item,
      title: libraryRowTitle(item),
      blobUrl: '',
      blob: null,
      text: '',
      error: '',
      loading: mode !== 'web',
    });
  }

  const groups = groupLibraryByDay(items);

  return (
    <ManageScaffold
      title={t('manage.library')}
      backTo={`/${botId}/manage`}
      narrow
    >
      <div className="expert-layout library-layout">
        <div className="expert-list-pane">
          {loading && !error ? <p className="manage-muted">{t('manage.loading')}</p> : null}
          {error ? <ErrorNotice error={error} pending={loading} onRetry={() => setLoadAttempt((value) => value + 1)} variant={items.length ? 'inline' : 'empty'} /> : null}
          {!loading && !error && items.length === 0 ? (
            <div className="manage-placeholder">
              <p>{t('library.emptyTitle')}</p>
              <p className="manage-muted">{t('library.emptyHint')}</p>
            </div>
          ) : null}
          {groups.map((group) => (
            <section key={group.label} className="library-group">
              <h2 className="library-day">{group.label}</h2>
              <ul className="expert-list">
                {group.items.map((item) => {
                  const type = libraryRowType(item);
                  const title = libraryRowTitle(item);
                  return (
                    <li
                      key={item.id}
                      className="library-row-wrap"
                      onMouseEnter={(event) => {
                        if (!wide || viewer) return;
                        setHover({
                          item,
                          type,
                          title,
                          ...placeHoverCard(event.currentTarget, type),
                        });
                      }}
                      onMouseLeave={() => {
                        setHover((current) => (current?.item?.id === item.id ? null : current));
                      }}
                    >
                      <button
                        type="button"
                        className="expert-list-item"
                        onClick={() => openItem(item)}
                      >
                        <LibraryGlyph type={type} thumbUrl={thumbs[item.id]} title={title} />
                        <span className="expert-list-copy">
                          <span
                            className={`expert-list-title${type === 'link' ? ' library-link-title' : ''}`}
                            title={type === 'link' ? (item.url || title) : title}
                          >
                            {title}
                          </span>
                        </span>
                        <span className="manage-row-chevron" aria-hidden="true">›</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      </div>
      {wide && hover && !viewer ? (
        <LibraryHoverCard
          item={hover.item}
          type={hover.type}
          title={hover.title}
          thumbUrl={thumbs[hover.item.id]}
          thumbFailed={Boolean(thumbFailed[hover.item.id])}
          timeText={libraryHoverTime(hover.item.created_at)}
          top={hover.top}
          left={hover.left}
        />
      ) : null}
      <LibraryViewer key={viewer ? `${botId}:${viewer.item.id}` : 'closed'} viewer={viewer} botId={botId} onClose={() => setViewer(null)} onRetry={() => setViewer((current) => current ? { ...current, loading: true, attempt: (current.attempt || 0) + 1 } : current)} />
    </ManageScaffold>
  );
}

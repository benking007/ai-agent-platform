import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { mybotsApi } from '../api.js';
import { searchApi } from '../searchApi.js';
import { Reader } from '../pages/Chat.jsx';
import LibraryViewer from '../pages/manage/LibraryViewers.jsx';
import { libraryOpenMode, libraryRowType } from '../lib/libraryPresentation.js';
import { handleDialogKey, isDialogBackdrop } from '../lib/dialogFocus.js';
import { mergeSearchGroups, searchFocusTarget, searchPage, searchRequestKeepsGroups, searchResultOrder, searchText, SEARCH_KINDS, searchItemKey } from '../lib/globalSearch.js';
import BotFace from './BotFace.jsx';
import { useInstrumentDetails } from '../features/investment/InstrumentDetailsProvider.jsx';
import { useTranslation } from './PreferencesProvider.jsx';
import './globalSearch.css';


function LibraryResult({ item, onClose, copy }) {
  const [viewer, setViewer] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let alive = true;
    let url = '';
    setViewer(null);
    mybotsApi.libraryItem(item.bot_id, item.id).then(async (data) => {
      const rowType = libraryRowType(data);
      const mode = libraryOpenMode(rowType);
      const result = { item: data, mode, rowType, title: data.title, loading: false, error: '', text: '', blob: null, blobUrl: '' };
      if (mode === 'markdown' || mode === 'text') result.text = await (await mybotsApi.libraryFile(item.bot_id, item.id)).text();
      else if (mode !== 'web') {
        const raw = await mybotsApi.libraryFile(item.bot_id, item.id);
        result.blob = mode === 'pdf' ? new Blob([raw], { type: 'application/pdf' }) : raw;
        if (!alive) return;
        url = URL.createObjectURL(result.blob);
        result.blobUrl = url;
      }
      if (alive) setViewer(result);
    }).catch(() => { if (alive) setViewer({ item, title: item.title, mode: 'file', error: copy.failed, loading: false }); });
    return () => { alive = false; if (url) URL.revokeObjectURL(url); };
  }, [item, attempt, copy.failed]);
  if (!viewer) return <div className="global-search-opening" role="status">{copy.open}</div>;
  return <LibraryViewer viewer={viewer} botId={item.bot_id} onClose={onClose} onRetry={() => setAttempt((value) => value + 1)} />;
}

export default function GlobalSearchDialog({ onClose }) {
  const { language } = useTranslation();
  const copy = searchText(language);
  const navigate = useNavigate();
  const instruments = useInstrumentDetails();
  const titleId = useId();
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('all');
  const [composing, setComposing] = useState(false);
  const [groups, setGroups] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState(null);
  const [openError, setOpenError] = useState(false);
  const panelRef = useRef(null);
  const inputRef = useRef(null);
  const requestRef = useRef(null);
  const openRef = useRef(null);
  const generationRef = useRef(0);
  const queryKeyRef = useRef(query);
  const retryPageRef = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = selected ? () => { openRef.current?.abort(); openRef.current = null; setSelected(null); setOpenError(false); } : onClose;

  useEffect(() => {
    const generation = ++generationRef.current;
    requestRef.current?.abort();
    retryPageRef.current = null;
    const keepGroups = searchRequestKeepsGroups(queryKeyRef.current, query);
    queryKeyRef.current = query;
    if (!keepGroups) setGroups({});
    setError(false); setLoading(true);
    if (composing) return undefined;
    const controller = new AbortController();
    requestRef.current = controller;
    let timedOut = false;
    let timeout;
    let productTimer;
    async function refreshProducts(left = 6) {
      if (controller.signal.aborted || generation !== generationRef.current) return;
      try {
        const data = await searchApi.search({ query, kind: 'product', signal: controller.signal });
        if (controller.signal.aborted || generation !== generationRef.current) return;
        const incoming = searchPage(data, 'product');
        setGroups((previous) => ({ ...previous, ...incoming }));
        if (incoming.product?.pending && left > 0) productTimer = window.setTimeout(() => { void refreshProducts(left - 1); }, 2000);
      } catch { /* Keep the visible results if a background catalogue refresh fails. */ }
    }
    const timer = window.setTimeout(() => {
      timeout = window.setTimeout(() => { timedOut = true; controller.abort(); }, 15000);
      searchApi.search({ query, kind, signal: controller.signal }).then((data) => {
        if (!controller.signal.aborted && generation === generationRef.current) {
          const next = searchPage(data, kind);
          setGroups(next);
          if (query.trim() && next.product?.pending) productTimer = window.setTimeout(() => { void refreshProducts(); }, 2000);
        }
      }).catch(() => { if ((!controller.signal.aborted || timedOut) && generation === generationRef.current) setError(true); }).finally(() => {
        window.clearTimeout(timeout);
        if (generation === generationRef.current && (!controller.signal.aborted || timedOut)) setLoading(false);
      });
    }, query.trim() ? 220 : 0);
    return () => { window.clearTimeout(timer); window.clearTimeout(timeout); window.clearTimeout(productTimer); controller.abort(); };
  }, [query, kind, attempt, composing]);

  useLayoutEffect(() => {
    const previous = document.activeElement;
    // A first lazy load briefly focuses its temporary loading dialog. That
    // node is gone by close time, so keep the real rail trigger as fallback.
    const trigger = document.querySelector('[data-rail="search"]');
    const root = document.getElementById('root');
    const previousInert = root?.inert;
    const previousOverflow = document.body.style.overflow;
    if (root) root.inert = true;
    document.body.style.overflow = 'hidden';
    inputRef.current?.focus({ preventScroll: true });
    const keydown = (event) => {
      if (event.defaultPrevented || document.querySelector('[data-feature-overlay]:not([inert])')) return;
      if (handleDialogKey(event, panelRef.current, () => closeRef.current?.())) return;
      if (event.isComposing || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
      const rows = [...(panelRef.current?.querySelectorAll('[data-search-result]') || [])];
      if (!rows.length) return;
      if (document.activeElement !== inputRef.current && !rows.includes(document.activeElement)) return;
      event.preventDefault();
      const index = rows.indexOf(document.activeElement);
      rows[index === -1 ? (event.key === 'ArrowDown' ? 0 : rows.length - 1) : (index + (event.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length]?.focus();
    };
    document.addEventListener('keydown', keydown);
    return () => {
      generationRef.current += 1; requestRef.current?.abort(); openRef.current?.abort();
      document.removeEventListener('keydown', keydown);
      if (root) root.inert = previousInert;
      document.body.style.overflow = previousOverflow;
      const target = searchFocusTarget(previous, [trigger, ...document.querySelectorAll('[data-rail="search"], .rail-toggle')], { width: window.innerWidth, height: window.innerHeight });
      if (target?.isConnected) target.focus({ preventScroll: true });
    };
  }, []);
  useLayoutEffect(() => {
    if (!selected) inputRef.current?.focus({ preventScroll: true });
    else panelRef.current?.querySelector('button')?.focus({ preventScroll: true });
  }, [selected]);
  useEffect(() => {
    if (selected?.item.category === 'product' && !instruments?.detailOpen) setSelected(null);
  }, [selected, instruments?.detailOpen]);

  async function more(category) {
    if (loading) return;
    if (kind === 'all') { setKind(category); return; }
    const cursor = groups[category]?.nextOffset;
    if (!cursor) return;
    const generation = generationRef.current;
    const controller = new AbortController(); requestRef.current = controller;
    let timedOut = false;
    const timeout = window.setTimeout(() => { timedOut = true; controller.abort(); }, 15000);
    setLoading(true); setError(false);
    retryPageRef.current = category;
    try {
      const data = await searchApi.search({ query, kind: category, offset: cursor, signal: controller.signal });
      if (!controller.signal.aborted && generation === generationRef.current) { retryPageRef.current = null; setGroups((previous) => mergeSearchGroups(previous, searchPage(data, category), true)); }
    } catch { if ((!controller.signal.aborted || timedOut) && generation === generationRef.current) setError(true); }
    finally { window.clearTimeout(timeout); if (generation === generationRef.current && (!controller.signal.aborted || timedOut)) setLoading(false); }
  }

  async function open(item) {
    setOpenError(false);
    if (item.category === 'bot') { navigate(`/${item.bot_id}`); onClose(); return; }
    if (item.category === 'product') { setSelected({ item }); instruments?.openInstrument(item); return; }
    if (item.category !== 'analysis') { setSelected({ item }); return; }
    const controller = new AbortController(); openRef.current?.abort(); openRef.current = controller;
    setSelected({ item, loading: true });
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      const data = await searchApi.analysis(item.id, controller.signal);
      if (controller.signal.aborted) return;
      if (Number(data.bot_id) !== Number(item.bot_id) || Number(data.id) !== Number(item.id)) throw new Error('mismatched result');
      setSelected({ item, reader: data.reader });
    } catch { if (openRef.current === controller) { setSelected(null); setOpenError(true); } }
    finally { window.clearTimeout(timeout); }
  }

  const items = searchResultOrder(query, kind).flatMap((category) => groups[category]?.items || []);
  const selectedItem = selected?.item;
  return createPortal(<div className="global-search-shade" onPointerDown={(event) => { if (isDialogBackdrop(event)) closeRef.current?.(); }}>
    <section ref={panelRef} className={`global-search-dialog${selected ? ' global-search-detail' : ''}`} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} inert={instruments?.detailOpen ? true : undefined} aria-hidden={instruments?.detailOpen ? true : undefined}>
      <h2 id={titleId} className="sr-only">{copy.title}</h2>
      {selected ? <>
        <button type="button" className="global-search-back" onClick={() => closeRef.current?.()} aria-label={copy.back}>‹ <span>{copy.back}</span></button>
        {selected.loading ? <p className="global-search-opening" role="status">{copy.open}</p> : null}
        {selected.reader ? <Reader reader={selected.reader} botId={selectedItem.bot_id} onClose={() => closeRef.current?.()} /> : null}
        {selectedItem.category === 'library' ? <LibraryResult item={selectedItem} copy={copy} onClose={() => closeRef.current?.()} /> : null}
      </> : <>
        <div className="global-search-input-row"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></svg><input ref={inputRef} type="search" value={query} maxLength={120} placeholder={copy.placeholder} aria-label={copy.placeholder} onChange={(event) => setQuery(event.target.value)} onCompositionStart={() => setComposing(true)} onCompositionEnd={() => setComposing(false)} onKeyDown={(event) => { if (event.key === 'Enter' && !event.isComposing && items[0]) { event.preventDefault(); void open(items[0]); } }} /><button type="button" className="wl-close-circle" onClick={onClose} aria-label={copy.close}>×</button></div>
        <div className="global-search-tabs" aria-label={copy.title}>{['all', ...SEARCH_KINDS].map((value) => <button type="button" key={value} aria-pressed={kind === value} onClick={() => setKind(value)}>{copy[value]}</button>)}</div>
        <div className="global-search-results" aria-busy={loading}>
          {!query.trim() && !loading && items.length ? <p className="global-search-recent">{copy.recent}</p> : null}
          {!loading && !error && !items.length ? <p className="global-search-notice">{groups.product?.pending ? copy.loading : copy.empty}</p> : null}
          {searchResultOrder(query, kind).map((category) => groups[category]?.items.length ? <section key={category} className="global-search-group"><h3>{copy[category]}</h3><ul>{groups[category].items.map((item) => <li key={searchItemKey(item)}><button type="button" data-search-result="" onClick={() => { void open(item); }}>
            {category === 'bot' ? <BotFace bot={{ id: item.bot_id, name: item.title, icon: item.icon }} size="sm" animated={false} /> : <span className="global-search-glyph" aria-hidden="true">{category === 'analysis' ? '↗' : category === 'library' ? '▤' : '◇'}</span>}
            <span className="global-search-item-copy"><strong title={item.title}>{item.title}</strong><span>{item.summary || item.bot_name || '—'}</span>{category !== 'bot' && item.bot_name ? <small>{item.bot_name}</small> : null}</span><span className="global-search-chevron" aria-hidden="true">›</span>
          </button></li>)}</ul>{groups[category].hasMore ? <button type="button" className="global-search-more" onClick={() => { void more(category); }} disabled={loading}>{copy.more}</button> : null}</section> : null)}
          {loading && !items.length ? <p className="global-search-notice" role="status">{copy.loading}</p> : null}
          {error || openError ? <div className="global-search-notice" role="alert"><p>{copy.failed}</p><button type="button" onClick={() => { setOpenError(false); if (retryPageRef.current) void more(retryPageRef.current); else setAttempt((value) => value + 1); }}>{copy.retry}</button></div> : null}
        </div>
      </>}
    </section>
  </div>, document.body);
}

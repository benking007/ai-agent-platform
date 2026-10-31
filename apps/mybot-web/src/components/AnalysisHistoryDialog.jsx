import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { mybotsApi } from '../api.js';
import { useTranslation } from './PreferencesProvider.jsx';
import { Reader } from '../pages/Chat.jsx';
import { analysisHistoryPage, analysisHistoryReader, analysisHistoryStatus, analysisHistoryTitle, mergeAnalysisHistory } from '../lib/analysisHistory.js';
import { formatBotShareDate } from '../lib/botSharePageStrings.js';
import { executionRegion } from '../lib/executionView.js';
import { handleDialogKey, isDialogBackdrop } from '../lib/dialogFocus.js';

export default function AnalysisHistoryDialog({ botId, anchorRef, triggerRef, onClose }) {
  const { t, language } = useTranslation();
  const titleId = useId();
  const [view, setView] = useState({ botId, items: [], hasMore: false, cursor: null, loading: true, error: false });
  const [selected, setSelected] = useState(null);
  const [region, setRegion] = useState(null);
  const panelRef = useRef(null);
  const closeRef = useRef(null);
  const requestRef = useRef(null);
  const generationRef = useRef(0);
  const busyRef = useRef(false);
  const closeActiveRef = useRef(null);
  const selectedRunRef = useRef(null);
  const retryCursorRef = useRef(null);
  const current = String(view.botId) === String(botId) ? view : { items: [], loading: true, error: false, hasMore: false, cursor: null };
  const fallback = t('analysisHistory.record');

  const load = useCallback(async (beforeId = null) => {
    if (busyRef.current) return;
    busyRef.current = true;
    const generation = generationRef.current;
    const controller = new AbortController();
    let timedOut = false;
    const timeout = window.setTimeout(() => { timedOut = true; controller.abort(); }, 15000);
    requestRef.current = controller;
    retryCursorRef.current = beforeId;
    setView((previous) => ({ ...previous, botId, loading: true, error: false }));
    try {
      const data = await mybotsApi.runs(botId, { limit: 30, beforeId, signal: controller.signal });
      if (controller.signal.aborted || generation !== generationRef.current) return;
      const page = analysisHistoryPage(data, botId, beforeId);
      setView((previous) => ({ botId, items: mergeAnalysisHistory(beforeId === null ? [] : previous.items, page.items), hasMore: page.hasMore, cursor: page.nextCursor, loading: false, error: false }));
    } catch {
      if ((!controller.signal.aborted || timedOut) && generation === generationRef.current) setView((previous) => ({ ...previous, loading: false, error: true }));
    } finally {
      window.clearTimeout(timeout);
      if (generation === generationRef.current) busyRef.current = false;
    }
  }, [botId]);

  useEffect(() => {
    generationRef.current += 1;
    busyRef.current = false;
    setSelected(null);
    setView({ botId, items: [], hasMore: false, cursor: null, loading: true, error: false });
    void load();
    return () => { generationRef.current += 1; requestRef.current?.abort(); busyRef.current = false; };
  }, [botId, load]);

  function closeReader() {
    setSelected(null);
  }
  closeActiveRef.current = selected ? closeReader : onClose;

  useLayoutEffect(() => {
    const anchor = anchorRef?.current?.closest('.chat-main') || anchorRef?.current;
    const measure = () => setRegion(executionRegion(anchor?.getBoundingClientRect(), { width: window.innerWidth, height: window.innerHeight }));
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (anchor) observer?.observe(anchor);
    window.addEventListener('resize', measure);
    window.addEventListener('scroll', measure, true);
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure); window.removeEventListener('scroll', measure, true); };
  }, [anchorRef]);

  useLayoutEffect(() => {
    const previousFocus = document.activeElement;
    const root = document.getElementById('root');
    const previousInert = root?.inert;
    const previousOverflow = document.body.style.overflow;
    if (root) root.inert = true;
    document.body.style.overflow = 'hidden';
    const keydown = (event) => {
      // The Page reader can open its own share dialog above this layer.
      if (event.defaultPrevented || document.querySelector('[data-feature-overlay]:not([inert])')) return;
      handleDialogKey(event, panelRef.current, () => closeActiveRef.current?.());
    };
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('keydown', keydown);
      if (root) root.inert = previousInert;
      document.body.style.overflow = previousOverflow;
      const target = previousFocus?.isConnected && previousFocus !== document.body ? previousFocus : triggerRef?.current;
      target?.focus({ preventScroll: true });
    };
  }, [triggerRef]);

  useLayoutEffect(() => {
    if (selected) panelRef.current?.querySelector('.reader-chip-btn')?.focus({ preventScroll: true });
    else {
      const previousItem = selectedRunRef.current && panelRef.current?.querySelector(`[data-analysis-run="${selectedRunRef.current}"]`);
      (previousItem || closeRef.current)?.focus({ preventScroll: true });
    }
  }, [selected]);

  const regionStyle = region ? { left: region.left, top: region.top, width: region.width, height: region.height } : undefined;
  return createPortal(
    <div className="analysis-history-shade" onPointerDown={(event) => { if (isDialogBackdrop(event)) closeActiveRef.current?.(); }}>
      <div className="execution-region" style={regionStyle} onPointerDown={(event) => { if (isDialogBackdrop(event)) closeActiveRef.current?.(); }}>
        {selected ? <div ref={panelRef} className="analysis-history-reader" tabIndex={-1}><Reader reader={selected.reader} botId={botId} onClose={closeReader} /></div> : (
          <section ref={panelRef} className="execution-drawer analysis-history-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
            <header className="execution-drawer-head"><h2 id={titleId}>{t('manage.analysisHistory')}</h2><button ref={closeRef} type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>×</button></header>
            <div className="execution-drawer-scroll" aria-busy={current.loading}>
              {current.loading && !current.items.length ? <p className="analysis-history-notice" role="status">{t('manage.loading')}</p> : null}
              {!current.loading && !current.error && !current.items.length ? <p className="analysis-history-notice">{t('analysisHistory.empty')}</p> : null}
              <ul className="analysis-history-list">{current.items.map((run) => {
                const reader = analysisHistoryReader(run, fallback);
                const date = formatBotShareDate(run.created_at, language);
                const content = <><span className="analysis-history-title">{analysisHistoryTitle(run, fallback)}</span><span className="analysis-history-meta"><span>{analysisHistoryStatus(run, language)}</span>{date ? <time dateTime={run.created_at}>{date}</time> : null}</span></>;
                return <li key={run.id}>{reader ? <button type="button" data-analysis-run={run.id} onClick={() => { selectedRunRef.current = run.id; setSelected({ id: run.id, reader }); }}>{content}<span className="manage-row-chevron" aria-hidden="true">›</span></button> : <div className="analysis-history-static">{content}</div>}</li>;
              })}</ul>
              {current.error ? <div className="analysis-history-notice" role="alert"><p>{t('analysisHistory.loadFailed')}</p><button type="button" onClick={() => { void load(retryCursorRef.current); }} disabled={current.loading}>{t('analysisHistory.retry')}</button></div> : null}
              {current.hasMore && !current.error ? <div className="analysis-history-more"><button type="button" onClick={() => { void load(current.cursor); }} disabled={current.loading}>{current.loading ? t('manage.loading') : t('analysisHistory.older')}</button></div> : null}
            </div>
          </section>
        )}
      </div>
    </div>, document.body,
  );
}

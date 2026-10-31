import { useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import TurnPlanCard from './TurnPlanCard.jsx';
import { isTurnPlanTerminal } from '../lib/turnPlan.js';
import { currentExecutionTurn, executionHistoryTurns, executionRegion } from '../lib/executionView.js';
import { handleDialogKey, isDialogBackdrop } from '../lib/dialogFocus.js';

function phaseLabel(turn, english) {
  const phase = turn.plan?.outcome || turn.plan?.phase || turn.run.status;
  const labels = {
    queued: ['排队', 'Queued'], planning: ['规划中', 'Planning'], running: ['执行中', 'Working'], finalizing: ['整理中', 'Finalizing'],
    paused: ['暂停', 'Paused'], waiting_user: ['待确认', 'Waiting for you'], completed: ['完成', 'Completed'], succeeded: ['完成', 'Completed'],
    partial: ['阶段性结果', 'Partial'], failed: ['未完成', 'Not completed'], cancelled: ['停止', 'Stopped'], expired: ['过期', 'Expired'],
  };
  return labels[phase]?.[english ? 1 : 0] || (english ? 'History' : '历史');
}

export function ExecutionHistoryDialog({ turns, language = 'zh', titleId, panelRef, closeRef, onClose, onSelect }) {
  const english = language === 'en';
  const label = (zh, en) => english ? en : zh;
  return (
    <section ref={panelRef} id="work-turn-history" className="execution-drawer execution-history-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
      <header className="execution-drawer-head"><h2 id={titleId}>{label('历史执行记录', 'Work history')}</h2><button ref={closeRef} type="button" className="execution-close" onClick={onClose} aria-label={label('关闭历史记录', 'Close work history')}>×</button></header>
      <div className="execution-drawer-scroll">
        {turns.length ? <ul className="execution-history-list">{turns.map((turn) => (
          <li key={turn.run.id}><button type="button" onClick={() => onSelect(turn.run.id)}>
            <span className="execution-history-title">{turn.run.user_message || turn.plan?.goal || label('执行记录', 'Work record')}</span>
            <span className="execution-history-meta">{phaseLabel(turn, english)}{turn.run.created_at ? <time dateTime={turn.run.created_at}> · {String(turn.run.created_at).slice(0, 16).replace('T', ' ')}</time> : null}</span>
          </button></li>
        ))}</ul> : <p className="execution-question">{label('暂无历史执行记录。', 'No work history yet.')}</p>}
      </div>
    </section>
  );
}

export default function ExecutionDrawer({ open, onClose, turns = [], currentRunId, initialRunId, anchorRef, language = 'zh', onControl, legacyStatus, legacySteps = [], liveRunId, connectionHint, onReconnect, onLegacyStop, legacyStopping = false }) {
  const english = language === 'en';
  const label = (zh, en) => english ? en : zh;
  const titleId = useId();
  const panelRef = useRef(null);
  const closeRef = useRef(null);
  const closeActiveRef = useRef(onClose);
  const [view, setView] = useState('current');
  const [historyRunId, setHistoryRunId] = useState(null);
  const [region, setRegion] = useState(null);
  const [supplementOpen, setSupplementOpen] = useState(false);
  const [supplement, setSupplement] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const historyTurns = executionHistoryTurns(turns);
  const current = currentExecutionTurn(turns, { initialRunId, currentRunId, liveRunId });
  const historical = view === 'history-detail';
  const selected = historical ? historyTurns.find((turn) => Number(turn.run.id) === Number(historyRunId)) : current;
  function closeActive() {
    if (historical) setView('history');
    else if (view === 'history') setView('current');
    else onClose?.();
  }
  closeActiveRef.current = closeActive;

  useLayoutEffect(() => {
    if (!open) return undefined;
    const measure = () => setRegion(executionRegion(anchorRef?.current?.getBoundingClientRect(), { width: window.innerWidth, height: window.innerHeight }));
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (anchorRef?.current) observer?.observe(anchorRef.current);
    window.addEventListener('resize', measure);
    window.addEventListener('scroll', measure, true);
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure); window.removeEventListener('scroll', measure, true); };
  }, [open, anchorRef]);

  useLayoutEffect(() => {
    if (!open) return undefined;
    setView('current'); setHistoryRunId(null);
    setSupplementOpen(false); setSupplement(''); setError('');
    const priorFocus = document.activeElement;
    const root = document.getElementById('root');
    const priorInert = root?.inert;
    const priorOverflow = document.body.style.overflow;
    if (root) root.inert = true;
    document.body.style.overflow = 'hidden';
    const keydown = (event) => handleDialogKey(event, panelRef.current, () => closeActiveRef.current?.());
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('keydown', keydown);
      if (root) root.inert = priorInert;
      document.body.style.overflow = priorOverflow;
      if (priorFocus?.isConnected) priorFocus.focus({ preventScroll: true });
      else anchorRef?.current?.querySelector('textarea')?.focus({ preventScroll: true });
    };
  }, [open, anchorRef]);

  useLayoutEffect(() => {
    if (!open) return;
    closeRef.current?.focus({ preventScroll: true });
    const scroll = panelRef.current?.querySelector('.execution-drawer-scroll');
    if (scroll) scroll.scrollTop = 0;
  }, [open, view, historyRunId]);

  if (!open) return null;
  const selectedPlan = selected?.plan;
  const canSteer = !historical && selectedPlan && !isTurnPlanTerminal(selectedPlan);
  const showLive = !historical && selected && Number(selected.run.id) === Number(liveRunId);
  const showLegacyLive = showLive && selected.run.status === 'running';
  const canStopLegacy = !historical && selected && ['running', 'queued'].includes(selected.run.status);
  async function submitSupplement(event) {
    event.preventDefault();
    if (!canSteer || !supplement.trim() || busy) return;
    const sentRun = Number(selectedPlan.run_id);
    setBusy(true); setError('');
    try {
      await onControl(selectedPlan, 'steer', supplement.trim());
      if (Number(selected?.run.id) === sentRun) { setSupplement(''); setSupplementOpen(false); }
    } catch (err) { setError(String(err?.message || label('操作尚未确认', 'Action unconfirmed'))); }
    finally { setBusy(false); }
  }
  const regionStyle = region ? { left: region.left, top: region.top, width: region.width, height: region.height } : undefined;
  const content = (
    <div className="execution-shade" onPointerDown={(event) => { if (isDialogBackdrop(event)) closeActiveRef.current?.(); }}>
      <div className="execution-region" style={regionStyle} onPointerDown={(event) => { if (isDialogBackdrop(event)) closeActiveRef.current?.(); }}>
        {view === 'history' ? <ExecutionHistoryDialog turns={historyTurns} language={language} titleId={titleId + '-history'} panelRef={panelRef} closeRef={closeRef} onClose={closeActive} onSelect={(runId) => { setHistoryRunId(runId); setView('history-detail'); }} /> : (
          <section ref={panelRef} id="work-turn-execution" className="execution-drawer" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
            <header className="execution-drawer-head"><h2 id={titleId}>{historical ? label('执行记录', 'Work record') : label('工作详情', 'Work details')}</h2><button ref={closeRef} type="button" className="execution-close" onClick={closeActive} aria-label={label('关闭工作详情', 'Close work details')}>×</button></header>
            <div className="execution-drawer-scroll">
              {selected?.run.user_message ? <p className="execution-question">{selected.run.user_message}</p> : null}
              {selectedPlan ? <TurnPlanCard key={selectedPlan.run_id} plan={selectedPlan} language={language} onControl={historical ? undefined : onControl} /> : <div className="execution-legacy">{showLegacyLive ? legacyStatus : <p>{selected ? phaseLabel(selected, english) : label('本轮还没有执行记录。', 'No execution records yet.')}</p>}{canStopLegacy && onLegacyStop ? <button type="button" disabled={legacyStopping} aria-busy={legacyStopping || undefined} onClick={() => { setError(''); Promise.resolve().then(() => onLegacyStop(selected.run.id)).catch((err) => setError(String(err?.message || label('停止结果尚未确认', 'Stop is not confirmed')))); }}>{legacyStopping ? label('正在停止…', 'Stopping…') : label('停止', 'Stop')}</button> : null}</div>}
              {showLive && legacySteps.length ? <details className="execution-tool-progress"><summary>{label('工具与执行记录', 'Tool and execution activity')}</summary><ol>{legacySteps.map((step, index) => <li key={index}>{String(step)}</li>)}</ol></details> : null}
              {selected?.run.progress_notes?.length ? <details className="execution-tool-progress"><summary>{label('执行记录', 'Execution activity')}</summary><ol>{selected.run.progress_notes.map((note, index) => <li key={index}>{String(note.text || note)}</li>)}</ol></details> : null}
              {showLive && connectionHint ? <p className="turn-connection-hint" role="status">{connectionHint} <button type="button" onClick={onReconnect}>{label('重新连接', 'Reconnect')}</button></p> : null}
              {canSteer && onControl ? <div className="execution-supplement">{supplementOpen ? <form onSubmit={submitSupplement}><label>{label('明确补充到本轮，不创建新消息', 'Add explicitly to this turn, not a new message')}<textarea rows={3} value={supplement} onChange={(event) => setSupplement(event.target.value)} disabled={busy} /></label><div><button type="button" onClick={() => setSupplementOpen(false)} disabled={busy}>{label('取消', 'Cancel')}</button><button type="submit" disabled={busy || !supplement.trim()}>{busy ? label('确认中…', 'Confirming…') : label('补充本轮要求', 'Add to this turn')}</button></div></form> : <button type="button" onClick={() => setSupplementOpen(true)}>{label('补充本轮要求', 'Add to this turn')}</button>}</div> : null}
              {error ? <p className="turn-plan-error" role="alert">{error}</p> : null}
            </div>
            <footer className="execution-footer"><button type="button" className="execution-history-link" onClick={() => { setView('history'); setSupplementOpen(false); setError(''); }}>{historical ? label('返回历史记录', 'Back to history') : label('历史执行记录', 'Work history')}</button></footer>
          </section>
        )}
      </div>
    </div>
  );
  return typeof document === 'undefined' ? content : createPortal(content, document.body);
}

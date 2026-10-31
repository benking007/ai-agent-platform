import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import TurnPlanCard from './TurnPlanCard.jsx';
import { isTurnPlanTerminal } from '../lib/turnPlan.js';
import { handleDialogKey, isDialogBackdrop } from '../lib/dialogFocus.js';

function phaseLabel(turn, english) {
  const phase = turn.plan?.outcome || turn.plan?.phase || turn.run.status;
  const labels = {
    queued: ['排队', 'Queued'], planning: ['规划中', 'Planning'], running: ['执行中', 'Working'], finalizing: ['整理中', 'Finalizing'],
    paused: ['暂停', 'Paused'], waiting_user: ['待确认', 'Waiting for you'], completed: ['完成', 'Completed'], succeeded: ['完成', 'Completed'],
    partial: ['阶段性结果', 'Partial'], failed: ['未完成', 'Not completed'], cancelled: ['停止', 'Stopped'],
  };
  return labels[phase]?.[english ? 1 : 0] || (english ? 'History' : '历史');
}

export default function ExecutionDrawer({ open, onClose, turns = [], currentRunId, initialRunId, language = 'zh', onControl, legacyStatus, legacySteps = [], liveRunId, connectionHint, onReconnect, onLegacyStop }) {
  const english = language === 'en';
  const label = (zh, en) => english ? en : zh;
  const titleId = useId();
  const panelRef = useRef(null);
  const closeRef = useRef(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [selectedId, setSelectedId] = useState(null);
  const [supplementOpen, setSupplementOpen] = useState(false);
  const [supplement, setSupplement] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const selected = turns.find((turn) => Number(turn.run.id) === Number(selectedId))
    || turns.find((turn) => Number(turn.run.id) === Number(initialRunId || currentRunId)) || turns[turns.length - 1];

  useEffect(() => {
    if (!open) return undefined;
    setSelectedId(initialRunId || currentRunId || null);
    setSupplementOpen(false); setSupplement(''); setError('');
    const priorFocus = document.activeElement;
    const root = document.getElementById('root');
    const priorInert = root?.inert;
    const priorOverflow = document.body.style.overflow;
    if (root) root.inert = true;
    document.body.style.overflow = 'hidden';
    closeRef.current?.focus({ preventScroll: true });
    const keydown = (event) => handleDialogKey(event, panelRef.current, () => onCloseRef.current?.());
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('keydown', keydown);
      if (root) root.inert = priorInert;
      document.body.style.overflow = priorOverflow;
      if (priorFocus?.isConnected) priorFocus.focus({ preventScroll: true });
    };
  }, [open]);

  if (!open) return null;
  const selectedPlan = selected?.plan;
  const canSteer = selectedPlan && !isTurnPlanTerminal(selectedPlan);
  const showLive = selected && Number(selected.run.id) === Number(liveRunId);
  const groups = [
    [label('当前工作', 'Current work'), turns.filter((turn) => turn.plan ? !isTurnPlanTerminal(turn.plan) && turn.plan.phase !== 'queued' : turn.run.status === 'running')],
    [label('排队', 'Queue'), turns.filter((turn) => (turn.plan?.phase || turn.run.status) === 'queued')],
    [label('历史', 'History'), turns.filter((turn) => turn.plan ? isTurnPlanTerminal(turn.plan) : !['running', 'queued'].includes(turn.run.status))],
  ];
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
  const content = (
    <div className="execution-shade" onPointerDown={(event) => { if (isDialogBackdrop(event)) onCloseRef.current?.(); }}>
      <section ref={panelRef} id="work-turn-execution" className="execution-drawer" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <div className="execution-drawer-grip" aria-hidden="true" />
        <header className="execution-drawer-head"><h2 id={titleId}>{label('工作详情', 'Work details')}</h2><button ref={closeRef} type="button" className="execution-close" onClick={onClose} aria-label={label('关闭工作详情', 'Close work details')}>×</button></header>
        <div className="execution-drawer-scroll">
          {turns.length ? <label className="execution-run-select">{label('工作轮次', 'Work turn')}<select value={selected?.run.id || ''} onChange={(event) => { setSelectedId(Number(event.target.value)); setSupplementOpen(false); setSupplement(''); setError(''); }} disabled={busy}>{groups.filter(([, group]) => group.length).map(([title, group]) => <optgroup key={title} label={title}>{group.map((turn) => <option key={turn.run.id} value={turn.run.id}>{phaseLabel(turn, english)} · {String(turn.run.user_message || turn.plan?.goal || `#${turn.run.id}`).slice(0, 70)}</option>)}</optgroup>)}</select></label> : null}
          {selected?.run.user_message ? <p className="execution-question">{selected.run.user_message}</p> : null}
          {selectedPlan ? <TurnPlanCard key={selectedPlan.run_id} plan={selectedPlan} language={language} onControl={onControl} /> : <div className="execution-legacy">{showLive ? legacyStatus : <p>{selected ? phaseLabel(selected, english) : label('本轮还没有执行记录。', 'No execution records yet.')}</p>}{showLive && onLegacyStop ? <button type="button" onClick={onLegacyStop}>{label('停止', 'Stop')}</button> : null}</div>}
          {showLive && legacySteps.length ? <details className="execution-tool-progress"><summary>{label('工具与执行记录', 'Tool and execution activity')}</summary><ol>{legacySteps.map((step, index) => <li key={index}>{String(step)}</li>)}</ol></details> : null}
          {selected?.run.progress_notes?.length ? <details className="execution-tool-progress"><summary>{label('历史执行记录', 'Previous execution activity')}</summary><ol>{selected.run.progress_notes.map((note, index) => <li key={index}>{String(note.text || note)}</li>)}</ol></details> : null}
          {connectionHint ? <p className="turn-connection-hint" role="status">{connectionHint} <button type="button" onClick={onReconnect}>{label('重新连接', 'Reconnect')}</button></p> : null}
          {canSteer && onControl ? <div className="execution-supplement">{supplementOpen ? <form onSubmit={submitSupplement}><label>{label('明确补充到所选轮次，不创建新消息', 'Add explicitly to the selected turn, not a new message')}<textarea rows={3} value={supplement} onChange={(event) => setSupplement(event.target.value)} disabled={busy} /></label><div><button type="button" onClick={() => setSupplementOpen(false)} disabled={busy}>{label('取消', 'Cancel')}</button><button type="submit" disabled={busy || !supplement.trim()}>{busy ? label('确认中…', 'Confirming…') : label('补充本轮要求', 'Add to this turn')}</button></div></form> : <button type="button" onClick={() => setSupplementOpen(true)}>{label('补充本轮要求', 'Add to this turn')}</button>}</div> : null}
          {error ? <p className="turn-plan-error" role="alert">{error}</p> : null}
        </div>
      </section>
    </div>
  );
  return typeof document === 'undefined' ? content : createPortal(content, document.body);
}

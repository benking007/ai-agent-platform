import { lazy, Suspense, useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useTranslation } from '../lib/i18n.js';
import {
  HTML_PREVIEW_MODAL_MAX_HEIGHT,
  HTML_PREVIEW_MODAL_MIN_HEIGHT,
  selectArtifactPreviewKind,
} from '../lib/artifactsLayout.js';
import { runStatusLabel } from '../lib/automationUtils.js';
import {
  extractSentinelDecisions,
  formatDurationMs,
  isNoHitRun,
  runDurationMs,
  runHitMessage,
  runSentinelReason,
} from '../lib/workflowScheduler.js';
import AutomationFeedback from './AutomationFeedback.jsx';
import HtmlArtifactPreview from './HtmlArtifactPreview.jsx';
import '../styles/workflow.css';

const AutomationFlowGraph = lazy(() => import('./AutomationFlowGraph.jsx'));

function asText(value) {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function validEntries(items) {
  return items.filter((item) => item && typeof item === 'object' && !Array.isArray(item));
}

function JsonBlock({ value, empty }) {
  const text = asText(value);
  if (!text || text === '{}' || text === '[]') {
    return <div className="empty-state">{empty}</div>;
  }
  return <pre className="auto-run-json">{text}</pre>;
}

export default function AutomationRunDetailModal({
  api,
  run,
  onClose,
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [preview, setPreview] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [activeView, setActiveView] = useState('flow');
  const [highlight, setHighlight] = useState('');
  const detailBody = useRef(null);
  const viewId = useId();

  useEffect(() => {
    setActiveView('flow');
    setHighlight('');
  }, [run?.run_id]);

  useEffect(() => {
    if (activeView !== 'detail' || !highlight) return;
    const section = detailBody.current?.querySelector(`[data-flow-section="${highlight}"]`);
    section?.scrollIntoView?.({ block: 'nearest' });
    section?.focus?.({ preventScroll: true });
  }, [activeView, highlight]);

  const showDetail = (section) => {
    setHighlight(section);
    setActiveView('detail');
  };

  useEffect(() => {
    if (!run?.run_id || !api?.runDetail) return undefined;
    let cancelled = false;
    setLoading(true);
    setError('');
    setDetail(null);
    setPreview(null);
    api.runDetail(run.run_id)
      .then((data) => {
        if (!cancelled) setDetail(data);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('automations.runDetailLoadFailed'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [api, run?.run_id, t]);

  const openPreview = async (path) => {
    if (!path || !run?.run_id) return;
    const kind = selectArtifactPreviewKind(path);
    setPreview({ path, content: '', error: '', kind });
    if (kind === 'html') {
      setPreviewLoading(false);
      return;
    }
    setPreviewLoading(true);
    try {
      const data = await api.runFile(run.run_id, path);
      setPreview({ path, content: data?.content || '', error: '', kind });
    } catch (err) {
      setPreview({
        path,
        content: '',
        error: err.message || t('automations.runFileLoadFailed'),
        kind,
      });
    } finally {
      setPreviewLoading(false);
    }
  };

  const openArtifacts = () => {
    const path = detail?.run?.output_path;
    const query = new URLSearchParams();
    if (path) query.set('path', path);
    if (run?.run_id != null) query.set('run_id', String(run.run_id));
    onClose?.();
    navigate(`/artifacts${query.toString() ? `?${query.toString()}` : ''}`);
  };

  const input = detail?.orchestrator?.input || {};
  const output = detail?.orchestrator?.output || {};
  const children = Array.isArray(detail?.children) ? detail.children : [];
  const gates = Array.isArray(detail?.gates) ? detail.gates : [];
  const artifacts = Array.isArray(detail?.artifacts) ? detail.artifacts : [];
  const report = detail?.report || {};
  const previewKind = selectArtifactPreviewKind(preview?.path);
  const sentinelDecisions = extractSentinelDecisions(detail);
  const noHit = isNoHitRun(detail?.run || run);
  const hitMessage = runHitMessage(detail?.run || run);
  const noHitReason = runSentinelReason(detail?.run || run);
  const noHitDuration = formatDurationMs(runDurationMs(detail?.run || run));

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal-card wl-dialog auto-run-detail-modal"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <div>
            <h2 className="modal-title">{t('automations.runDetailTitle')}</h2>
            <p className="modal-desc">
              {run?.task_name || t('automations.deletedTask')} · #{run?.run_id}
              {detail?.run?.outcome_status
                ? ` · ${runStatusLabel(asText(detail.run.outcome_status), t)}`
                : detail?.run?.status ? ` · ${runStatusLabel(asText(detail.run.status), t)}` : ''}
              {detail?.run?.report_quality_band
                ? ` · quality ${detail.run.report_quality_band}${detail.run.report_quality_score == null ? '' : `/${detail.run.report_quality_score}`}`
                : ''}
            </p>
          </div>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>

        {loading && <div className="empty-state">{t('automations.runDetailLoading')}</div>}
        {error && <div className="auth-error">{error}</div>}

        {!loading && !error && detail && (
          <>
          <div className="workflow-tabs" role="group" aria-label={t('automations.flowViewLabel')}>
            <button type="button" aria-pressed={activeView === 'flow'} aria-controls={`${viewId}-flow`} onClick={() => setActiveView('flow')}>
              {t('automations.flowTab')}
            </button>
            <button type="button" aria-pressed={activeView === 'detail'} aria-controls={`${viewId}-detail`} onClick={() => setActiveView('detail')}>
              {t('automations.flowDetailTab')}
            </button>
          </div>
          <div id={`${viewId}-flow`} className="auto-run-detail-body workflow-panel workflow-flow-panel" hidden={activeView !== 'flow'}>
            {activeView === 'flow' && <Suspense fallback={<div className="empty-state">{t('automations.runDetailLoading')}</div>}>
              <AutomationFlowGraph detail={detail} onShowDetail={showDetail} />
            </Suspense>}
          </div>
          <div id={`${viewId}-detail`} className="auto-run-detail-body workflow-panel" hidden={activeView !== 'detail'} ref={detailBody}>
            {(noHit || sentinelDecisions.length > 0 || hitMessage) && (
              <section className={`auto-run-section auto-sentinel-trace${noHit ? ' is-no-hit' : ''}`}>
                <h3>{t('workflowRun.sentinelTrace')}</h3>
                {noHit && <p className="auto-sentinel-hint">{t('workflowRun.noHit')}</p>}
                {noHitReason && (
                  <p><span className="field-label">{t('workflowRun.noHitReason')}</span> {noHitReason}</p>
                )}
                {noHitDuration && (
                  <p><span className="field-label">{t('workflowRun.noHitDuration')}</span> {noHitDuration}</p>
                )}
                {hitMessage && (
                  <p className="auto-run-hit-message"><span className="field-label">{t('workflowRun.hitMessage')}</span> {hitMessage}</p>
                )}
                {sentinelDecisions.map((decision, index) => (
                  <article key={`${decision.nodeId}-${index}`} className={`auto-sentinel-decision${decision.hit ? ' is-hit' : ' is-miss'}`}>
                    <strong>{decision.nodeName || decision.nodeType || t('workflowRun.sentinelTrace')}</strong>
                    <span>{decision.hit ? t('workflowNode.watchTestHit') : t('workflowNode.watchTestMiss')}</span>
                    {decision.reason && <p>{decision.reason}</p>}
                    {decision.durationMs > 0 && <small>{formatDurationMs(decision.durationMs)}</small>}
                  </article>
                ))}
              </section>
            )}
            <section data-flow-section="input" tabIndex={-1} className={`auto-run-section${highlight === 'input' ? ' workflow-detail-highlight' : ''}`}>
              <h3>{t('automations.runOrchestratorInput')}</h3>
              <div className="field-label">{t('automations.runTaskPrompt')}</div>
              {input.task_prompt ? (
                <div className="auto-prompt-block markdown-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{asText(input.task_prompt)}</ReactMarkdown>
                </div>
              ) : (
                <div className="empty-state">{t('automations.runNoPrompt')}</div>
              )}
              <div className="field-label">{t('automations.runPlan')}</div>
              <JsonBlock value={input.plan} empty={t('automations.runNoPlan')} />
            </section>

            <section className="auto-run-section">
              <h3>{t('automations.runOrchestratorOutput')}</h3>
              <div className="field-label">{t('automations.runVerdict')}</div>
              <JsonBlock value={output.verdict} empty={t('common.noData')} />
              <div className="field-label">{t('automations.runFinalization')}</div>
              <JsonBlock value={output.finalization} empty={t('common.noData')} />
            </section>

            <section data-flow-section="children" tabIndex={-1} className={`auto-run-section${highlight === 'children' ? ' workflow-detail-highlight' : ''}`}>
              <h3>{t('automations.runChildren')}</h3>
              {children.length === 0 && (
                <div className="empty-state">{t('automations.runNoChildren')}</div>
              )}
              {validEntries(children).map((child) => (
                <article key={`${child.round}-${child.child_id}`} className="auto-run-child">
                  <header>
                    <strong>{asText(child.child_id) || 'child'}</strong>
                    <span>
                      round {asText(child.round) || '—'} · {asText(child.status) || '—'}
                    </span>
                  </header>
                  <div className="field-label">{t('automations.runChildAssignment')}</div>
                  <JsonBlock value={child.assignment} empty={t('common.noData')} />
                  <div className="field-label">{t('automations.runChildResult')}</div>
                  <JsonBlock value={child.result} empty={t('common.noData')} />
                  <div className="field-label">{t('automations.runChildRaw')}</div>
                  {child.raw_output ? (
                    <pre className="auto-run-json">{asText(child.raw_output)}</pre>
                  ) : (
                    <div className="empty-state">{t('common.noData')}</div>
                  )}
                  <div className="field-label">{t('automations.runGates')}</div>
                  <JsonBlock value={child.gate} empty={t('common.noData')} />
                </article>
              ))}
            </section>

            <section data-flow-section="gates" tabIndex={-1} className={`auto-run-section${highlight === 'gates' ? ' workflow-detail-highlight' : ''}`}>
              <h3>{t('automations.runGates')}</h3>
              {gates.length === 0 && <div className="empty-state">{t('common.noData')}</div>}
              {validEntries(gates).map((gate, index) => (
                <JsonBlock
                  key={gate.path || `${gate.round || index}`}
                  value={gate}
                  empty={t('common.noData')}
                />
              ))}
            </section>

            <section data-flow-section="report" tabIndex={-1} className={`auto-run-section${highlight === 'report' ? ' workflow-detail-highlight' : ''}`}>
              <div className="auto-run-section-head">
                <h3>{t('automations.runReport')}</h3>
                {report.path && (
                  <button type="button" className="btn-ghost" onClick={() => openPreview(report.path)}>
                    {t('automations.runPreviewFile')}
                  </button>
                )}
              </div>
              {report.exists && report.excerpt ? (
                <div className="auto-prompt-block markdown-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{asText(report.excerpt)}</ReactMarkdown>
                </div>
              ) : (
                <div className="empty-state">{t('automations.runNoWorkspace')}</div>
              )}
            </section>

            <AutomationFeedback
              api={api}
              taskId={detail?.run?.task_id}
              runId={detail?.run?.run_id}
            />

            <section data-flow-section="artifacts" tabIndex={-1} className={`auto-run-section${highlight === 'artifacts' ? ' workflow-detail-highlight' : ''}`}>
              <div className="auto-run-section-head">
                <h3>{t('automations.runArtifacts')}</h3>
                <button type="button" className="btn-ghost" onClick={openArtifacts}>
                  {t('automations.runOpenArtifacts')}
                </button>
              </div>
              {artifacts.length === 0 && (
                <div className="empty-state">{t('automations.runNoWorkspace')}</div>
              )}
              {validEntries(artifacts).map((file) => (
                <div key={file.path} className="auto-run-file-row">
                  <span>{asText(file.path)}</span>
                  <button type="button" className="btn-ghost" onClick={() => openPreview(file.path)}>
                    {t('automations.runPreviewFile')}
                  </button>
                </div>
              ))}
            </section>

            {(preview || previewLoading) && (
              <section className="auto-run-section">
                <h3>{preview?.path || t('automations.runPreviewFile')}</h3>
                {previewLoading && <div className="empty-state">{t('common.loading')}</div>}
                {preview?.error && <div className="auth-error">{preview.error}</div>}
                {!previewLoading && !preview?.error && previewKind === 'markdown' && (
                  <div className="auto-prompt-block markdown-body">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{preview.content || ''}</ReactMarkdown>
                  </div>
                )}
                {!previewLoading && !preview?.error && previewKind === 'html' && (
                  <HtmlArtifactPreview
                    path={preview.path}
                    title={preview.path}
                    className="auto-run-html-preview"
                    emptyClassName="empty-state"
                    errorClassName="auth-error"
                    minHeight={HTML_PREVIEW_MODAL_MIN_HEIGHT}
                    maxHeight={HTML_PREVIEW_MODAL_MAX_HEIGHT}
                    fallbackKey="automations.runFileLoadFailed"
                  />
                )}
                {!previewLoading && !preview?.error && previewKind === 'source' && (
                  <pre className="auto-run-json">{preview?.content || t('common.noData')}</pre>
                )}
              </section>
            )}
          </div>
          </>
        )}

        <div className="modal-actions">
          <button type="button" className="btn-secondary" onClick={onClose}>
            {t('common.close')}
          </button>
          <button type="button" className="btn-primary" onClick={openArtifacts} disabled={!detail}>
            {t('automations.runOpenArtifacts')}
          </button>
        </div>
      </div>
    </div>
  );
}

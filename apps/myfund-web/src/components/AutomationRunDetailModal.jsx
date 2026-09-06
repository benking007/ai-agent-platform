import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useTranslation } from '../lib/i18n.js';
import { runStatusLabel } from '../lib/automationUtils.js';
import AutomationFeedback from './AutomationFeedback.jsx';

function asText(value) {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function extOf(path = '') {
  const name = String(path).split('/').pop() || '';
  const index = name.lastIndexOf('.');
  return index >= 0 ? name.slice(index + 1).toLowerCase() : '';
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
    setPreviewLoading(true);
    setPreview({ path, content: '', error: '' });
    try {
      const data = await api.runFile(run.run_id, path);
      setPreview({ path, content: data?.content || '', error: '' });
    } catch (err) {
      setPreview({
        path,
        content: '',
        error: err.message || t('automations.runFileLoadFailed'),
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
  const previewExt = extOf(preview?.path);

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
                ? ` · ${runStatusLabel(detail.run.outcome_status, t)}`
                : detail?.run?.status ? ` · ${runStatusLabel(detail.run.status, t)}` : ''}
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
          <div className="auto-run-detail-body">
            <section className="auto-run-section">
              <h3>{t('automations.runOrchestratorInput')}</h3>
              <div className="field-label">{t('automations.runTaskPrompt')}</div>
              {input.task_prompt ? (
                <div className="auto-prompt-block markdown-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{input.task_prompt}</ReactMarkdown>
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

            <section className="auto-run-section">
              <h3>{t('automations.runChildren')}</h3>
              {children.length === 0 && (
                <div className="empty-state">{t('automations.runNoChildren')}</div>
              )}
              {children.map((child) => (
                <article key={`${child.round}-${child.child_id}`} className="auto-run-child">
                  <header>
                    <strong>{child.child_id || 'child'}</strong>
                    <span>
                      round {child.round || '—'} · {child.status || '—'}
                    </span>
                  </header>
                  <div className="field-label">{t('automations.runChildAssignment')}</div>
                  <JsonBlock value={child.assignment} empty={t('common.noData')} />
                  <div className="field-label">{t('automations.runChildResult')}</div>
                  <JsonBlock value={child.result} empty={t('common.noData')} />
                  <div className="field-label">{t('automations.runChildRaw')}</div>
                  {child.raw_output ? (
                    <pre className="auto-run-json">{child.raw_output}</pre>
                  ) : (
                    <div className="empty-state">{t('common.noData')}</div>
                  )}
                  <div className="field-label">{t('automations.runGates')}</div>
                  <JsonBlock value={child.gate} empty={t('common.noData')} />
                </article>
              ))}
            </section>

            <section className="auto-run-section">
              <h3>{t('automations.runGates')}</h3>
              {gates.length === 0 && <div className="empty-state">{t('common.noData')}</div>}
              {gates.map((gate, index) => (
                <JsonBlock
                  key={gate.path || `${gate.round || index}`}
                  value={gate}
                  empty={t('common.noData')}
                />
              ))}
            </section>

            <section className="auto-run-section">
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
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{report.excerpt}</ReactMarkdown>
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

            <section className="auto-run-section">
              <div className="auto-run-section-head">
                <h3>{t('automations.runArtifacts')}</h3>
                <button type="button" className="btn-ghost" onClick={openArtifacts}>
                  {t('automations.runOpenArtifacts')}
                </button>
              </div>
              {artifacts.length === 0 && (
                <div className="empty-state">{t('automations.runNoWorkspace')}</div>
              )}
              {artifacts.map((file) => (
                <div key={file.path} className="auto-run-file-row">
                  <span>{file.path}</span>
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
                {!previewLoading && !preview?.error && previewExt === 'md' && (
                  <div className="auto-prompt-block markdown-body">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{preview.content || ''}</ReactMarkdown>
                  </div>
                )}
                {!previewLoading && !preview?.error && previewExt !== 'md' && (
                  <pre className="auto-run-json">{preview?.content || t('common.noData')}</pre>
                )}
              </section>
            )}
          </div>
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

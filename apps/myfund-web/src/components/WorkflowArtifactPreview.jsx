import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { selectArtifactPreviewKind } from '../lib/artifactsLayout.js';
import { detailHasArtifact, runRecordId } from '../lib/workflowCanvasRun.js';
import { useTranslation } from '../lib/i18n.js';
import HtmlArtifactPreview from './HtmlArtifactPreview.jsx';
import '../styles/workflow-designer.css';

function pickPreviewPath(detail) {
  if (detail?.report?.path) return detail.report.path;
  const files = Array.isArray(detail?.artifacts) ? detail.artifacts : [];
  const hit = files.find((item) => item && item.path);
  return hit?.path || detail?.run?.output_path || '';
}

export default function WorkflowArtifactPreview({ api, run, onClose }) {
  const { t } = useTranslation();
  const runId = runRecordId(run);
  const [detail, setDetail] = useState(null);
  const [content, setContent] = useState('');
  const [path, setPath] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!runId || !api?.runDetail) return undefined;
    let cancelled = false;
    setLoading(true);
    setError('');
    setDetail(null);
    setContent('');
    setPath('');
    api.runDetail(runId)
      .then(async (data) => {
        if (cancelled) return;
        setDetail(data);
        const nextPath = pickPreviewPath(data);
        setPath(nextPath);
        if (!nextPath && data?.report?.excerpt) {
          setContent(String(data.report.excerpt));
          return;
        }
        if (nextPath && api.runFile && selectArtifactPreviewKind(nextPath) !== 'html') {
          const file = await api.runFile(runId, nextPath);
          if (!cancelled) setContent(file?.content || '');
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('workflowRun.previewLoadFailed'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [api, runId, t]);

  const kind = selectArtifactPreviewKind(path);
  const excerpt = !path && (content || detail?.report?.excerpt);
  const empty = !loading && !error && !content && !excerpt && kind !== 'html';

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog workflow-artifact-modal" onClick={(event) => event.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{t('workflowRun.artifactPreview')}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>×</button>
        </div>
        {loading && <div className="empty-state">{t('common.loading')}</div>}
        {error && <div className="auth-error">{error}</div>}
        {!loading && !error && kind === 'html' && path && (
          <HtmlArtifactPreview
            path={path}
            title={path}
            className="auto-run-html-preview"
            emptyClassName="empty-state"
            errorClassName="auth-error"
            fallbackKey="workflowRun.previewLoadFailed"
          />
        )}
        {!loading && !error && kind === 'markdown' && (
          <div className="auto-prompt-block markdown-body">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{content || excerpt || ''}</ReactMarkdown>
          </div>
        )}
        {!loading && !error && kind === 'source' && (content || excerpt) && (
          <pre className="auto-run-json">{content || excerpt}</pre>
        )}
        {empty && !detailHasArtifact(detail) && (
          <div className="empty-state">{t('workflowRun.previewEmpty')}</div>
        )}
        <div className="modal-actions">
          <button type="button" className="btn-secondary" onClick={onClose}>{t('common.close')}</button>
        </div>
      </div>
    </div>
  );
}

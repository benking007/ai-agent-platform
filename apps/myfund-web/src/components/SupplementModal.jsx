import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  SUPPLEMENT_MAX_LEN,
  buildSupplementPayload,
  runTaskDisplayName,
  supplementSuccessToast,
} from '../lib/automationUtils.js';

const HINT = '补充 ask_user 待确认所需信息，将写入任务提示词，后续调度/手动运行都会带上';
const PLACEHOLDER = '例如：标的改为 600519.SH，监控频率改为每 30 分钟';

export default function SupplementModal({ open, run, onClose, onSupplemented, onFailed }) {
  const [content, setContent] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return undefined;
    setContent('');
    setSaving(false);
    setError('');
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose, run?.id]);

  if (!open || !run) return null;

  const trimmed = content.trim();
  const canSubmit = Boolean(trimmed) && trimmed.length <= SUPPLEMENT_MAX_LEN && !saving;
  const title = `askuser 补充 · ${runTaskDisplayName(run)}`;

  const submit = async (rerun) => {
    if (!trimmed) {
      setError('请输入补充信息');
      return;
    }
    if (trimmed.length > SUPPLEMENT_MAX_LEN) {
      setError(`补充信息不能超过 ${SUPPLEMENT_MAX_LEN} 字`);
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = buildSupplementPayload(content, rerun);
      const resp = await automationsApi.supplementTask(run.task_id, payload);
      const started = rerun && resp?.rerun_started !== false;
      const toast = started
        ? supplementSuccessToast(true, resp?.skip_reason)
        : resp?.skip_reason
          ? '任务运行中，稍后可查看'
          : supplementSuccessToast(false);
      onSupplemented?.({ toast, rerun, resp });
      onClose?.();
    } catch (err) {
      const message = err.message || '补充失败';
      setError(message);
      onFailed?.(message);
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog auto-supplement-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">askuser 补充</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <p className="modal-desc">{HINT}</p>
        <p className="auto-supplement-task">{title}</p>
        <textarea
          className="input input-area auto-supplement-textarea"
          rows={5}
          maxLength={SUPPLEMENT_MAX_LEN}
          placeholder={PLACEHOLDER}
          value={content}
          onChange={(e) => {
            setError('');
            setContent(e.target.value.slice(0, SUPPLEMENT_MAX_LEN));
          }}
        />
        <div className="auto-supplement-count">
          {content.length}/{SUPPLEMENT_MAX_LEN}
        </div>

        {error && <div className="auth-error">{error}</div>}

        <div className="modal-actions auto-confirm-actions">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => submit(false)}
            disabled={!canSubmit}
          >
            {saving ? '处理中…' : '仅补充'}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit(true)}
            disabled={!canSubmit}
          >
            {saving ? '处理中…' : '补充并重新运行'}
          </button>
        </div>
      </div>
    </div>
  );
}

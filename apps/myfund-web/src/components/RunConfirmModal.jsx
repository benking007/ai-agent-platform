import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  buildConfirmPayload,
  confirmSuccessToast,
  normalizeRunPending,
  runTaskDisplayName,
} from '../lib/automationUtils.js';

const HINT = '执行结果需要你确认后继续';

function emptyDraft() {
  return { source: 'choice', selected: '', custom: '' };
}

export default function RunConfirmModal({ open, run, onClose, onConfirmed, onFailed }) {
  const [draft, setDraft] = useState(emptyDraft);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const pending = normalizeRunPending(run);
  const choices = pending?.choices || [];
  const allowCustom = pending?.allow_custom ?? (!choices.length);
  const question = pending?.question || `确认「${runTaskDisplayName(run)}」的执行结果`;

  useEffect(() => {
    if (!open) return undefined;
    setDraft(emptyDraft());
    setSaving(false);
    setError('');
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose, run?.id]);

  if (!open || !run) return null;

  const answer = draft.source === 'custom'
    ? draft.custom.trim()
    : String(draft.selected || '').trim();
  const canSubmit = Boolean(answer) && !saving;

  const pickChoice = (value) => {
    setError('');
    setDraft((prev) => ({ ...prev, source: 'choice', selected: value }));
  };

  const pickCustom = () => {
    setError('');
    setDraft((prev) => ({ ...prev, source: 'custom' }));
  };

  const submit = async (rerun) => {
    if (!answer) {
      setError('请选择或输入确认内容');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = buildConfirmPayload(answer, rerun);
      const resp = await automationsApi.confirmRun(run.id, payload);
      const started = rerun && resp?.rerun_started !== false;
      const toast = started
        ? confirmSuccessToast(true, resp?.skip_reason)
        : resp?.skip_reason
          ? `已确认（未重新运行：${resp.skip_reason}）`
          : confirmSuccessToast(false);
      onConfirmed?.({ toast, rerun, resp });
      onClose?.();
    } catch (err) {
      const message = err.message || '确认失败';
      setError(message);
      onFailed?.(message);
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog auto-confirm-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{question}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <p className="modal-desc">{HINT}</p>

        {choices.length > 0 && (
          <div className="auto-confirm-choices" role="radiogroup" aria-label="确认选项">
            {choices.map((choice) => {
              const checked = draft.source === 'choice' && draft.selected === choice;
              return (
                <label key={choice} className={`auto-confirm-choice${checked ? ' is-on' : ''}`}>
                  <input
                    type="radio"
                    name="run-confirm-choice"
                    value={choice}
                    checked={checked}
                    onChange={() => pickChoice(choice)}
                  />
                  <span>{choice}</span>
                </label>
              );
            })}
          </div>
        )}

        {allowCustom && (
          <label className={`auto-confirm-custom${draft.source === 'custom' ? ' is-on' : ''}`}>
            <input
              type="radio"
              name="run-confirm-choice"
              value="__custom__"
              checked={draft.source === 'custom'}
              onChange={pickCustom}
            />
            <span>自定义输入</span>
            <textarea
              className="input input-area"
              rows={3}
              placeholder="输入你的确认内容"
              value={draft.custom}
              onFocus={pickCustom}
              onChange={(e) => setDraft((prev) => ({ ...prev, source: 'custom', custom: e.target.value }))}
            />
          </label>
        )}

        {error && <div className="auth-error">{error}</div>}

        <div className="modal-actions auto-confirm-actions">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => submit(false)}
            disabled={!canSubmit}
          >
            {saving ? '处理中…' : '只确认'}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit(true)}
            disabled={!canSubmit}
          >
            {saving ? '处理中…' : '确认并重新运行'}
          </button>
        </div>
      </div>
    </div>
  );
}

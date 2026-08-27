import { useEffect, useState } from 'react';

export default function ConfirmDialog({
  open,
  title,
  message,
  confirmText = '确定',
  danger = false,
  className = '',
  onClose,
  onConfirm,
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return undefined;
    setSaving(false);
    setError('');
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const go = async () => {
    setSaving(true);
    setError('');
    try {
      await onConfirm();
      onClose();
    } catch (err) {
      setError(err.message || '操作失败');
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className={`modal-card wl-dialog ${className}`.trim()} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <p className="modal-desc">{message}</p>
        {error && <div className="auth-error">{error}</div>}
        <div className="modal-actions">
          <button type="button" className="btn-secondary" onClick={onClose}>
            取消
          </button>
          <button
            type="button"
            className={danger ? 'btn-danger-outline' : 'btn-primary'}
            onClick={go}
            disabled={saving}
          >
            {saving ? '处理中…' : confirmText}
          </button>
        </div>
      </div>
    </div>
  );
}

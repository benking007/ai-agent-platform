import { useState } from 'react';

/**
 * 「添加标的」居中模态 — 参照视觉规范图 3 弹窗样式
 * props: { open, typeLabel, onClose, onAdd }
 * onAdd({ symbol, name }) 返回 Promise；失败时抛出错误，模态内展示并保持打开
 */
export default function AddSymbolModal({ open, typeLabel = '股票', onClose, onAdd }) {
  const [symbol, setSymbol] = useState('');
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  if (!open) return null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    const sym = symbol.trim();
    if (!sym) return;
    setError('');
    setSubmitting(true);
    try {
      await onAdd({ symbol: sym, name: name.trim() });
      setSymbol('');
      setName('');
      setSubmitting(false);
      onClose();
    } catch (err) {
      setError(err.message || '添加失败，请稍后再试');
      setSubmitting(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">添加{typeLabel}</h2>
          <button className="modal-close" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <p className="modal-desc">将{typeLabel}代码保存到当前列表。</p>

        {error && <div className="auth-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <label className="field-label" htmlFor="symbol-input">
            {typeLabel}代码
          </label>
          <input
            id="symbol-input"
            className="input"
            placeholder="如 600519 / 00700 / AAPL / 510300"
            value={symbol}
            onChange={(e) => setSymbol(e.target.value)}
            autoFocus
            disabled={submitting}
          />

          <label className="field-label" htmlFor="symbol-name" style={{ marginTop: 12 }}>
            名称（可选）
          </label>
          <input
            id="symbol-name"
            className="input"
            placeholder="如 贵州茅台"
            value={name}
            onChange={(e) => setName(e.target.value)}
            disabled={submitting}
          />
          <p className="modal-help">支持 A 股、港股、美股或 ETF 标的代码。</p>

          <div className="modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={submitting}>
              取消
            </button>
            <button type="submit" className="btn-primary" disabled={!symbol.trim() || submitting}>
              {submitting ? '添加中…' : '添加'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

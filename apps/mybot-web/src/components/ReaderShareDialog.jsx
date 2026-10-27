import { useEffect, useState } from 'react';
import { copyTextToClipboard } from '../lib/clipboard.js';
import { formatReaderShareText } from '../lib/readerShare.js';

/**
 * 分享弹窗视觉与文案对齐 myfund ShareDialog（确认 → 完成），
 * mybot 暂无会话级 /api/shares，此处复制研报全文供用户自行分享。
 */
export default function ReaderShareDialog({ open, reader, onClose }) {
  const [step, setStep] = useState('confirm');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return undefined;
    setStep('confirm');
    setBusy(false);
    setError('');
    const onKey = (event) => {
      if (event.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open || !reader) return null;

  const copyFull = async () => {
    setBusy(true);
    setError('');
    try {
      const text = formatReaderShareText(reader);
      if (!text.trim()) throw new Error('没有可复制的内容');
      const copied = await copyTextToClipboard(text);
      if (!copied) throw new Error('复制失败，请手动选择全文');
      setStep('done');
    } catch (err) {
      setError(err?.message || '复制失败');
    } finally {
      setBusy(false);
    }
  };

  const title = step === 'done' ? '已复制研报' : '分享研报';

  return (
    <div
      className="reader-share-overlay"
      onClick={onClose}
      role="presentation"
      data-testid="reader-share-dialog"
    >
      <div
        className="reader-share-card share-dialog"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-labelledby="reader-share-title"
      >
        <div className="reader-share-header">
          <h2 id="reader-share-title" className="reader-share-title">{title}</h2>
          <button type="button" className="reader-share-close" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>

        {step === 'confirm' && (
          <>
            <p className="reader-share-desc">
              复制后的全文可粘贴到邮件或聊天。请检查是否包含敏感或隐私内容。
            </p>
            {error ? <p className="reader-share-error">{error}</p> : null}
            <div className="reader-share-actions">
              <button type="button" className="reader-share-primary" onClick={copyFull} disabled={busy}>
                {busy ? '复制中…' : '复制研报全文'}
              </button>
            </div>
          </>
        )}

        {step === 'done' && (
          <>
            <p className="reader-share-desc">研报全文已复制到剪贴板，可粘贴到任意应用继续分享。</p>
            <div className="reader-share-actions">
              <button type="button" className="reader-share-primary" onClick={onClose}>
                完成
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

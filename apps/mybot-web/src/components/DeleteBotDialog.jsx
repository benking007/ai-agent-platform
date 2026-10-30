import ErrorNotice from './ErrorNotice.jsx';
import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from './PreferencesProvider.jsx';

export default function DeleteBotDialog({ bot, busy, error, onCancel, onConfirm, triggerRef }) {
  const { t } = useTranslation();
  const dialogRef = useRef(null);
  const cancelRef = useRef(null);

  useEffect(() => {
    cancelRef.current?.focus();
    return () => triggerRef.current?.focus();
  }, [triggerRef]);

  useEffect(() => {
    if (busy) dialogRef.current?.focus();
    else cancelRef.current?.focus();
  }, [busy]);

  function onKeyDown(event) {
    if (event.key === 'Escape') {
      event.stopPropagation();
      event.preventDefault();
      if (!busy) onCancel();
    }
    if (event.key !== 'Tab') return;
    const controls = [...dialogRef.current.querySelectorAll('button:not(:disabled)')];
    if (!controls.length) {
      event.preventDefault();
      return;
    }
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  return createPortal(
    <div className="modal-overlay" onClick={() => { if (!busy) onCancel(); }}>
      <div
        className="modal-card delete-bot-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="delete-bot-title"
        aria-describedby="delete-bot-description"
        aria-busy={busy}
        tabIndex={-1}
        ref={dialogRef}
        onClick={(event) => event.stopPropagation()}
        onKeyDown={onKeyDown}
      >
        <h2 className="modal-title" id="delete-bot-title">{t('bot.delete')}</h2>
        <p className="delete-bot-name">{bot.name}</p>
        <p className="modal-desc" id="delete-bot-description">{t('bot.deletePrompt')}</p>
        {error ? <ErrorNotice error={error} /> : null}
        <div className="modal-actions">
          <button type="button" className="btn-ghost" ref={cancelRef} onClick={onCancel} disabled={busy}>
            {t('bot.cancel')}
          </button>
          <button type="button" className="btn-primary delete-bot-confirm" onClick={onConfirm} disabled={busy}>
            {busy ? t('bot.deleting') : t('bot.confirmDelete')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

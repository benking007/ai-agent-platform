import { useEffect, useMemo, useState } from 'react';
import { chatApi, sharesApi } from '../api/client.js';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
import { useTranslation } from '../lib/i18n.js';
import {
  alignTurnsToServer,
  copyTextToClipboard,
  groupMessagesIntoTurns,
  sessionMessagesOf,
  shareUrlFromCreateResult,
} from '../lib/shareLogic.js';

function originOf() {
  if (typeof window === 'undefined' || !window.location) return '';
  return window.location.origin || '';
}

export default function ShareDialog({
  open,
  messages = [],
  sessionId = null,
  onClose,
}) {
  const { t, language } = useTranslation();
  const [step, setStep] = useState('select');
  const [selected, setSelected] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [shareUrl, setShareUrl] = useState('');
  const turns = useMemo(() => groupMessagesIntoTurns(messages), [messages]);

  useEffect(() => {
    if (!open) return undefined;
    setStep('select');
    setSelected([]);
    setBusy(false);
    setError('');
    setShareUrl('');
    const onKey = (event) => {
      if (event.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const selectedCount = selected.length;
  const allSelected = turns.length > 0 && selectedCount === turns.length;
  const timezone = resolveUserTimezone();

  const toggleTurn = (index) => {
    setSelected((prev) => (
      prev.includes(index) ? prev.filter((item) => item !== index) : [...prev, index]
    ));
  };

  const selectAll = () => setSelected(turns.map((turn) => turn.index));
  const clearSelection = () => setSelected([]);

  const goConfirm = () => {
    if (!selectedCount) {
      setError(t('chat.share.needSelection'));
      return;
    }
    setError('');
    setStep('confirm');
  };

  const createAndCopy = async () => {
    if (!sessionId) {
      setError(t('chat.share.missingSession'));
      return;
    }
    setBusy(true);
    setError('');
    try {
      let freshMessages = messages;
      try {
        const fresh = await chatApi.session(sessionId);
        const fromServer = sessionMessagesOf(fresh);
        if (fromServer.length) freshMessages = fromServer;
      } catch {
        // 会话拉取失败则回退本地消息
      }
      const freshTurns = groupMessagesIntoTurns(freshMessages);
      const aligned = alignTurnsToServer(freshTurns, selected);
      const messageIds = aligned.messageIds;
      if (aligned.missing || !messageIds.length) {
        setError(t('chat.share.missingIds'));
        return;
      }
      const result = await sharesApi.create({
        session_id: sessionId,
        message_ids: messageIds,
      });
      const url = shareUrlFromCreateResult(result, originOf());
      if (!url) throw new Error(t('chat.share.createFailed'));
      const copied = await copyTextToClipboard(url);
      if (!copied) throw new Error(t('chat.copyFailed'));
      setShareUrl(url);
      setStep('done');
    } catch (err) {
      setError(err?.message || t('chat.share.createFailed'));
    } finally {
      setBusy(false);
    }
  };

  const title = step === 'select'
    ? t('chat.share.selectTitle')
    : t('chat.share.confirmTitle');

  return (
    <div className="modal-overlay" onClick={onClose} data-testid="share-dialog">
      <div className="modal-card wl-dialog share-dialog" onClick={(event) => event.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>

        {step === 'select' && (
          <>
            {turns.length === 0 ? (
              <p className="modal-desc">{t('chat.share.emptyTurns')}</p>
            ) : (
              <ul className="share-turn-list">
                {turns.map((turn) => {
                  const checked = selected.includes(turn.index);
                  const timeLabel = formatUserTime(turn.createdAt, {
                    language,
                    timezone,
                    style: 'compact',
                  });
                  return (
                    <li key={turn.index}>
                      <label className={`share-turn${checked ? ' is-on' : ''}`}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleTurn(turn.index)}
                        />
                        <span className="share-turn-index">{turn.index}</span>
                        <span className="share-turn-body">
                          <span className="share-turn-summary">
                            {turn.summary || t('chat.share.untitledTurn')}
                          </span>
                          <span className="share-turn-meta">
                            {t('chat.share.messageCount', { count: turn.messageCount })}
                            {timeLabel ? ` · ${timeLabel}` : ''}
                          </span>
                        </span>
                      </label>
                    </li>
                  );
                })}
              </ul>
            )}
            {error && <div className="auth-error">{error}</div>}
            <div className="share-dialog-footer">
              <div className="share-dialog-count">
                {t('chat.share.selectedCount', { count: selectedCount })}
              </div>
              <div className="modal-actions share-dialog-actions">
                <button type="button" className="btn-ghost" onClick={allSelected ? clearSelection : selectAll}>
                  {allSelected ? t('chat.share.clearSelection') : t('chat.share.selectAll')}
                </button>
                <button type="button" className="btn-ghost" onClick={clearSelection}>
                  {t('chat.share.clearSelection')}
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  onClick={goConfirm}
                  disabled={!turns.length}
                >
                  {t('chat.share.createLink')}
                </button>
              </div>
            </div>
          </>
        )}

        {step === 'confirm' && (
          <>
            <p className="modal-desc">{t('chat.share.privacyHint')}</p>
            {error && <div className="auth-error">{error}</div>}
            <div className="modal-actions">
              <button type="button" className="btn-primary" onClick={createAndCopy} disabled={busy}>
                {busy ? t('common.submitting') : t('chat.share.createAndCopy')}
              </button>
            </div>
          </>
        )}

        {step === 'done' && (
          <>
            <label className="field-label" htmlFor="share-public-url">{t('chat.share.linkLabel')}</label>
            <input
              id="share-public-url"
              className="input share-url-input"
              value={shareUrl}
              readOnly
              onFocus={(event) => event.currentTarget.select()}
            />
            <div className="modal-actions">
              <button type="button" className="btn-primary" disabled>
                {t('chat.share.copiedDone')}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

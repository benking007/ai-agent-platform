import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { mybotsApi } from '../api.js';
import ErrorNotice from '../components/ErrorNotice.jsx';
import IconPicker from '../components/IconPicker.jsx';
import { compactIcon, ICON_COLORS, ICON_SHAPES } from '../lib/botIcon.js';
import { useTranslation } from '../components/PreferencesProvider.jsx';

function randomIcon() {
  const shape = ICON_SHAPES[Math.floor(Math.random() * ICON_SHAPES.length)].id;
  const color = ICON_COLORS[Math.floor(Math.random() * ICON_COLORS.length)];
  return { shape, color };
}

export default function NewBot({ onClose, onCreated }) {
  const { t } = useTranslation();
  const [name, setName] = useState('');
  const [persona, setPersona] = useState('');
  const [icon, setIcon] = useState(randomIcon);
  const [enabled, setEnabled] = useState(true);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const dialogRef = useRef(null);
  const nameRef = useRef(null);
  const mountedRef = useRef(false);
  const submitLock = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    const trigger = document.activeElement;
    const overflow = document.body.style.overflow;
    const backgrounds = [...document.querySelectorAll('.app-shell')].map((element) => ({ element, inert: element.inert }));
    backgrounds.forEach(({ element }) => { element.inert = true; });
    document.body.style.overflow = 'hidden';
    nameRef.current?.focus({ preventScroll: true });
    return () => {
      mountedRef.current = false;
      backgrounds.forEach(({ element, inert }) => { element.inert = inert; });
      document.body.style.overflow = overflow;
      if (trigger?.isConnected) trigger.focus({ preventScroll: true });
    };
  }, []);

  useEffect(() => {
    if (busy) dialogRef.current?.focus({ preventScroll: true });
  }, [busy]);

  function close() {
    if (!submitLock.current) onClose();
  }

  function onKeyDown(event) {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
      return;
    }
    if (event.key !== 'Tab') return;
    const controls = [...dialogRef.current.querySelectorAll('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), summary')]
      .filter((element) => !element.matches(':disabled') && element.getClientRects().length);
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (!first) { event.preventDefault(); return; }
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (submitLock.current || !name.trim()) return;
    submitLock.current = true;
    setBusy(true);
    setError(null);
    try {
      const body = { name: name.trim(), persona: persona.trim(), enabled, icon: compactIcon(icon) };
      const bot = await mybotsApi.create(body);
      if (mountedRef.current) onCreated({ ...body, ...bot });
    } catch (err) {
      if (mountedRef.current) setError(err);
    } finally {
      submitLock.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  return createPortal(
    <div className="modal-overlay new-bot-overlay" data-testid="new-bot-dialog" onClick={(event) => { if (event.target === event.currentTarget) close(); }}>
      <section className="modal-card new-bot-dialog" role="dialog" aria-modal="true" aria-labelledby="new-bot-title" aria-describedby="new-bot-description" aria-busy={busy} tabIndex={-1} ref={dialogRef} onKeyDown={onKeyDown}>
        <div className="modal-header">
          <h2 className="modal-title" id="new-bot-title">{t('bot.newTitle')}</h2>
          <button type="button" className="wl-close-circle" aria-label={t('common.close')} onClick={close} disabled={busy}>×</button>
        </div>
        <p className="modal-desc" id="new-bot-description">{t('bot.newDescription')}</p>
        <form className="new-bot-form" onSubmit={submit}>
          <div className="new-bot-scroll">
            <fieldset className="new-bot-fields" disabled={busy}>
              <div className="new-bot-avatar">
                <span className="field-label">{t('bot.avatar')}</span>
                <IconPicker value={icon} name={name} onChange={setIcon} />
              </div>
              <div className="new-bot-details">
                <label className="field-label" htmlFor="new-bot-name">{t('bot.name')}</label>
                <input id="new-bot-name" className="input" ref={nameRef} placeholder={t('bot.name')} value={name} onChange={(event) => setName(event.target.value)} required maxLength={64} autoComplete="off" />
                <label className="field-label" htmlFor="new-bot-persona">{t('bot.persona')}</label>
                <textarea id="new-bot-persona" className="input" placeholder={t('bot.persona')} value={persona} onChange={(event) => setPersona(event.target.value)} rows={5} />
                <label className="check new-bot-enabled">
                  <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
                  {t('bot.enabled')}
                </label>
              </div>
            </fieldset>
            {error ? <ErrorNotice error={error} /> : null}
          </div>
          <div className="modal-actions new-bot-actions">
            <button type="button" className="btn-ghost" onClick={close} disabled={busy}>{t('bot.cancel')}</button>
            <button type="submit" className="btn-primary" disabled={busy || !name.trim()}>{busy ? t('bot.creating') : t('bot.create')}</button>
          </div>
        </form>
      </section>
    </div>,
    document.body,
  );
}

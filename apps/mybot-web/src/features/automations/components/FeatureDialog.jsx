import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from '../../../components/PreferencesProvider.jsx';
import '../styles/feature.css';

const layers = [];
let backgroundState = null;
function syncLayers() {
  layers.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
  layers.forEach((element, index) => { element.inert = index !== layers.length - 1; });
}
function registerLayer(element) {
  if (!layers.length) {
    backgroundState = {
      overflow: document.body.style.overflow,
      elements: [...document.querySelectorAll('.app-shell')].map((shell) => ({ shell, inert: shell.inert })),
    };
    backgroundState.elements.forEach(({ shell }) => { shell.inert = true; });
    document.body.style.overflow = 'hidden';
  }
  layers.push(element);
  syncLayers();
  return () => {
    const index = layers.indexOf(element);
    if (index !== -1) layers.splice(index, 1);
    element.inert = false;
    if (layers.length) syncLayers();
    else if (backgroundState) {
      backgroundState.elements.forEach(({ shell, inert }) => { shell.inert = inert; });
      document.body.style.overflow = backgroundState.overflow;
      backgroundState = null;
    }
  };
}

export default function FeatureDialog({ title, onClose, busy = false, wide = false, children, actions, className = '', style }) {
  const { t } = useTranslation();
  const root = useRef(null);
  const dialog = useRef(null);
  const keyboard = useRef(null);
  useEffect(() => {
    const previous = document.activeElement;
    const unregister = registerLayer(root.current);
    dialog.current?.focus({ preventScroll: true });
    const onKey = (event) => { if (!root.current?.inert && !event.defaultPrevented) keyboard.current?.(event); };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      unregister();
      if (previous?.isConnected && !previous.closest('[inert]')) previous.focus({ preventScroll: true });
    };
  }, []);
  function keydown(event) {
    if (event.defaultPrevented) return;
    if (event.key === 'Escape') {
      event.preventDefault(); event.stopPropagation();
      if (!busy) onClose();
    }
    if (event.key !== 'Tab') return;
    const panel = dialog.current.querySelector('.workflow-node-edit-modal') || dialog.current;
    const controls = [...panel.querySelectorAll('button, input, textarea, select, summary, a[href], [tabindex="0"]')]
      .filter((el) => !el.matches(':disabled') && el.getClientRects().length);
    const first = controls[0], last = controls[controls.length - 1];
    if (!first) { event.preventDefault(); return; }
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog.current)) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
  }
  keyboard.current = keydown;
  return createPortal(
    <div className={`modal-overlay automation-feature feature-overlay ${className}`} style={style} ref={root} data-feature-overlay="" onClick={(event) => { if (!busy && event.target === event.currentTarget) onClose(); }}>
      <section className={`modal-card feature-dialog${wide ? ' feature-dialog-wide' : ''}`} role="dialog" aria-modal="true" aria-label={title} aria-busy={busy} tabIndex={-1} ref={dialog}>
        <header className="modal-header feature-header"><h2 className="modal-title">{title}</h2><button type="button" className="wl-close-circle" onClick={onClose} disabled={busy} aria-label={t('common.close')}>×</button></header>
        <div className="feature-body">{children}</div>
        {actions ? <footer className="feature-actions">{actions}</footer> : null}
      </section>
    </div>, document.body,
  );
}

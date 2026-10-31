import { useLayoutEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { handleDialogKey, isDialogBackdrop } from '../lib/dialogFocus.js';

const layers = [];
let background = null;
function registerLayer(element) {
  if (!layers.length) {
    const root = document.getElementById('root');
    background = { root, inert: root?.inert, overflow: document.body.style.overflow };
    if (root) root.inert = true;
    document.body.style.overflow = 'hidden';
  }
  layers.push(element);
  layers.forEach((layer, i) => { layer.inert = i !== layers.length - 1; });
  return () => {
    const index = layers.indexOf(element);
    if (index >= 0) layers.splice(index, 1);
    element.inert = false;
    if (layers.length) layers.forEach((layer, i) => { layer.inert = i !== layers.length - 1; });
    else if (background) {
      if (background.root) background.root.inert = background.inert;
      document.body.style.overflow = background.overflow;
      background = null;
    }
  };
}

export default function SettingsModalFrame({ title, onClose, closeLabel, className = '', children, sidebar, busy = false }) {
  const layerRef = useRef(null);
  const panelRef = useRef(null);
  const closeRef = useRef(onClose);
  const busyRef = useRef(busy);
  closeRef.current = onClose;
  busyRef.current = busy;
  useLayoutEffect(() => {
    const previous = document.activeElement;
    const unregister = registerLayer(layerRef.current);
    panelRef.current?.focus({ preventScroll: true });
    const keydown = (event) => {
      if (layerRef.current?.inert || event.defaultPrevented) return;
      handleDialogKey(event, panelRef.current, () => { if (!busyRef.current) closeRef.current?.(); });
    };
    document.addEventListener('keydown', keydown);
    return () => {
      document.removeEventListener('keydown', keydown);
      unregister();
      if (previous?.isConnected && !previous.closest('[inert]')) previous.focus({ preventScroll: true });
    };
  }, []);
  return createPortal(<div ref={layerRef} className={`settings-shade ${className}`} data-settings-layer="" onPointerDown={(event) => { if (!busy && isDialogBackdrop(event)) onClose?.(); }}>
    <section ref={panelRef} className="settings-modal" role="dialog" aria-modal="true" aria-label={title} aria-busy={busy} tabIndex={-1}>
      {sidebar ? <aside className="settings-nav">{sidebar}</aside> : null}
      <div className="settings-main"><header className="settings-header"><h2>{title}</h2><button type="button" className="wl-close-circle" onClick={onClose} disabled={busy} aria-label={closeLabel}>×</button></header><div className="settings-scroll">{children}</div></div>
    </section>
  </div>, document.body);
}

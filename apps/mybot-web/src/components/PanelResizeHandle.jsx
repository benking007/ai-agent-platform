import { useEffect, useRef, useState } from 'react';
import { keyboardPanelWidth, pointerPanelWidth, settlePanelWidth } from '../lib/panelSizing.js';

export default function PanelResizeHandle({ side, value, minimum, maximum, onResize, label, controls }) {
  const drag = useRef(null);
  const node = useRef(null);
  const callback = useRef(onResize);
  callback.current = onResize;
  const [active, setActive] = useState(false);

  function end(cancel = false, event) {
    const state = drag.current;
    if (!state || (event && event.pointerId !== state.pointer)) return;
    if (event?.type === 'pointerup') {
      state.latest = pointerPanelWidth({ side, start: state.start, startX: state.x,
        clientX: event.clientX, minimum: state.minimum, maximum: state.maximum });
    }
    drag.current = null;
    const width = cancel ? state.start : settlePanelWidth({ side, start: state.start,
      width: state.latest, minimum: state.minimum, maximum: state.maximum });
    callback.current(width, !cancel, cancel ? 'cancel' : 'end');
    try { node.current?.releasePointerCapture(state.pointer); } catch { /* Pointer already released. */ }
    setActive(false);
  }

  useEffect(() => {
    if (!active) return undefined;
    const previousCursor = document.body.style.cursor;
    const previousSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const escape = (event) => { if (event.key === 'Escape') { event.preventDefault(); end(true); } };
    window.addEventListener('keydown', escape, true);
    return () => {
      window.removeEventListener('keydown', escape, true);
      document.body.style.cursor = previousCursor;
      document.body.style.userSelect = previousSelect;
    };
  }, [active]);

  useEffect(() => () => {
    if (drag.current) callback.current(drag.current.start, false, 'cancel');
  }, []);

  return <div
    ref={node}
    className={`panel-resize-handle panel-resize-${side}${active ? ' dragging' : ''}`}
    role="separator"
    tabIndex={0}
    aria-label={label}
    aria-orientation="vertical"
    aria-valuemin={minimum}
    aria-valuemax={maximum}
    aria-valuenow={value}
    aria-controls={controls}
    onPointerDown={(event) => {
      if (drag.current || event.button !== 0 || maximum <= minimum) return;
      event.preventDefault();
      event.currentTarget.focus({ preventScroll: true });
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = { pointer: event.pointerId, x: event.clientX, start: value, latest: value, minimum, maximum };
      callback.current(value, false, 'start');
      setActive(true);
    }}
    onPointerMove={(event) => {
      const state = drag.current;
      if (!state || state.pointer !== event.pointerId) return;
      state.latest = pointerPanelWidth({ side, start: state.start, startX: state.x,
        clientX: event.clientX, minimum: state.minimum, maximum: state.maximum });
      callback.current(state.latest, false);
    }}
    onPointerUp={(event) => end(false, event)}
    onPointerCancel={(event) => end(false, event)}
    onLostPointerCapture={(event) => end(false, event)}
    onKeyDown={(event) => {
      if (drag.current) return;
      const next = keyboardPanelWidth({ side, key: event.key, value, maximum, minimum });
      if (next == null) return;
      event.preventDefault();
      onResize(next, true);
    }}
  />;
}

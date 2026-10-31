import { useEffect, useRef, useState } from 'react';
import { keyboardPanelWidth, pointerPanelWidth } from '../lib/panelSizing.js';

export default function PanelResizeHandle({ side, value, minimum, maximum, onResize, label, controls }) {
  const drag = useRef(null);
  const node = useRef(null);
  const callback = useRef(onResize);
  callback.current = onResize;
  const [active, setActive] = useState(false);

  function end(cancel = false) {
    const state = drag.current;
    if (!state) return;
    drag.current = null;
    callback.current(cancel ? state.start : state.latest, !cancel);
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
    if (drag.current) callback.current(drag.current.start, false);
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
      if (event.button !== 0 || maximum <= minimum) return;
      event.preventDefault();
      event.currentTarget.focus({ preventScroll: true });
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = { pointer: event.pointerId, x: event.clientX, start: value, latest: value };
      setActive(true);
    }}
    onPointerMove={(event) => {
      const state = drag.current;
      if (!state || state.pointer !== event.pointerId) return;
      state.latest = pointerPanelWidth({ side, start: state.start, startX: state.x, clientX: event.clientX, minimum, maximum });
      callback.current(state.latest, false);
    }}
    onPointerUp={() => end(false)}
    onPointerCancel={() => end(true)}
    onLostPointerCapture={() => end(true)}
    onDoubleClick={() => onResize(minimum, true)}
    onKeyDown={(event) => {
      if (drag.current) return;
      const next = keyboardPanelWidth({ side, key: event.key, value, maximum, minimum });
      if (next == null) return;
      event.preventDefault();
      onResize(next, true);
    }}
  />;
}

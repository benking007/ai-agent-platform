import { useEffect, useRef } from 'react';
import { animationLean, animationOffset, resolveIcon } from '../lib/botIcon.js';

/** size maps to --avatar-sm/md/lg/xl. sm = inline, md = rail, lg = display (#178). */
export default function BotFace({
  bot,
  icon,
  name,
  size = 'md',
  animated = true,
  busy = false,
  className = '',
}) {
  const source = bot || { icon, name };
  const resolved = resolveIcon(source);
  const faceRef = useRef(null);
  const classes = [
    'bot-face',
    `bot-face-${size}`,
    animated ? 'anim' : '',
    busy ? 'busy' : '',
    className,
  ].filter(Boolean).join(' ');

  useEffect(() => {
    const face = faceRef.current;
    if (!face) return undefined;
    // Picker cells and rail plates opt in with data-gaze-root so the frame,
    // not only the glyph pixels, drives the look. Otherwise the face itself.
    const root = face.closest('[data-gaze-root]') || face;

    const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const clear = () => {
      face.classList.remove('gaze');
      face.style.removeProperty('--gaze-x');
      face.style.removeProperty('--gaze-y');
    };

    const move = (event) => {
      if (reduced()) {
        clear();
        return;
      }
      const rect = face.getBoundingClientRect();
      const halfW = rect.width / 2;
      const halfH = rect.height / 2;
      if (!halfW || !halfH) return;
      const nx = Math.max(-1, Math.min(1, (event.clientX - (rect.left + halfW)) / halfW));
      const ny = Math.max(-1, Math.min(1, (event.clientY - (rect.top + halfH)) / halfH));
      face.style.setProperty('--gaze-x', nx.toFixed(3));
      face.style.setProperty('--gaze-y', ny.toFixed(3));
      face.classList.add('gaze');
    };

    root.addEventListener('pointermove', move);
    root.addEventListener('pointerleave', clear);
    return () => {
      root.removeEventListener('pointermove', move);
      root.removeEventListener('pointerleave', clear);
      clear();
    };
  }, []);

  return (
    <span
      ref={faceRef}
      className={classes}
      data-shape={resolved.shape}
      style={{
        '--face': resolved.color,
        '--face-delay': animationOffset(source),
        '--face-lean': animationLean(source),
      }}
      aria-hidden="true"
    >
      <span className="eyes">
        <span className="eye left" />
        <span className="eye right" />
      </span>
    </span>
  );
}

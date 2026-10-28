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
  const classes = [
    'bot-face',
    `bot-face-${size}`,
    animated ? 'anim' : '',
    busy ? 'busy' : '',
    className,
  ].filter(Boolean).join(' ');
  return (
    <span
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

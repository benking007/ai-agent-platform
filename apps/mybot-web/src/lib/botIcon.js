/** Compact bot icon config: `{ shape, color }`. */

export const ICON_SHAPES = [
  { id: 'square', label: '方形' },
  { id: 'diamond', label: '菱形' },
  { id: 'hexagon', label: '六边形' },
  { id: 'circle', label: '圆形' },
  { id: 'capsule', label: '胶囊' },
];

const CANONICAL_SHAPES = new Set(ICON_SHAPES.map((item) => item.id));

/** Older saved ids. Mapped on read and again when the picker saves. */
const LEGACY_SHAPE_MAP = {
  rounded: 'square',
  'soft-square': 'square',
  squircle: 'square',
  pill: 'capsule',
  bean: 'capsule',
};

export function canonicalShape(shape) {
  const id = String(shape || '').trim().toLowerCase();
  if (!id) return '';
  if (CANONICAL_SHAPES.has(id)) return id;
  if (LEGACY_SHAPE_MAP[id]) return LEGACY_SHAPE_MAP[id];
  return 'circle';
}

export const ICON_COLORS = [
  '#F97316',
  '#EF4444',
  '#E11D48',
  '#A855F7',
  '#6366F1',
  '#3B82F6',
  '#0EA5E9',
  '#14B8A6',
  '#22C55E',
  '#EAB308',
  '#111418',
];

const COLOR_RE = /^#[0-9A-Fa-f]{6}$/;

function hashSeed(value) {
  const text = String(value || '0');
  let hash = 0;
  for (let i = 0; i < text.length; i += 1) {
    hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
  }
  return hash;
}

export function parseIcon(value) {
  if (!value) return null;
  let raw = value;
  if (typeof raw === 'string') {
    try {
      raw = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (typeof raw !== 'object' || Array.isArray(raw)) return null;
  const shape = canonicalShape(raw.shape);
  const color = String(raw.color || '').trim();
  const out = {};
  if (shape) out.shape = shape;
  if (COLOR_RE.test(color)) out.color = color.toUpperCase();
  return Object.keys(out).length ? out : null;
}

export function fallbackIcon(bot) {
  const hash = hashSeed(bot?.id ?? bot?.name);
  return {
    shape: ICON_SHAPES[hash % ICON_SHAPES.length].id,
    color: ICON_COLORS[hash % ICON_COLORS.length],
  };
}

export function resolveIcon(bot) {
  const parsed = parseIcon(bot?.icon);
  const fallback = fallbackIcon(bot);
  return {
    shape: parsed?.shape || fallback.shape,
    color: parsed?.color || fallback.color,
  };
}

export function compactIcon(icon) {
  const parsed = parseIcon(icon);
  if (!parsed?.shape && !parsed?.color) return null;
  return {
    ...(parsed.shape ? { shape: parsed.shape } : {}),
    ...(parsed.color ? { color: parsed.color } : {}),
  };
}

export function botBlurb(bot) {
  const text = String(
    bot?.persona || bot?.greeting || bot?.description || '',
  ).replace(/\s+/g, ' ').trim();
  if (text) return text.length > 120 ? `${text.slice(0, 119)}…` : text;
  const name = String(bot?.name || '').trim();
  return name ? `和${name}聊一聊` : '发一条消息，开始对话';
}

export function animationOffset(bot) {
  return `${(hashSeed(bot?.id ?? bot?.name) % 17) * 0.13}s`;
}

export function animationLean(bot) {
  const hash = hashSeed(bot?.id ?? bot?.name);
  return `${18 + (hash % 16)}deg`;
}

/** Compact bot icon config: `{ shape, color }`. */

import { translate } from './i18n.js';

const SUPPORTED_ICON_SHAPES = [
  { id: 'square', label: '方形' },
  { id: 'diamond', label: '菱形' },
  { id: 'hexagon', label: '六边形' },
  { id: 'circle', label: '圆形' },
  { id: 'capsule', label: '胶囊' },
  { id: 'blob', label: '云朵' },
  { id: 'star', label: '四角星' },
  { id: 'clover', label: '三叶' },
  { id: 'heart', label: '心形' },
  { id: 'flower', label: '花瓣' },
  { id: 'drop', label: '水滴' },
  { id: 'triangle', label: '三角' },
  { id: 'pentagon', label: '五边形' },
  { id: 'splat', label: '溅星' },
];

// Retired picker options remain readable so editing a name or color never
// silently changes an existing Bot's saved avatar.
const RETIRED_SHAPES = ['blob', 'star', 'clover', 'heart', 'flower', 'drop', 'splat'];
export const ICON_SHAPES = SUPPORTED_ICON_SHAPES.filter((item) => !RETIRED_SHAPES.includes(item.id));
const CANONICAL_SHAPES = new Set(SUPPORTED_ICON_SHAPES.map((item) => item.id));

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
  '#EAB308',
  '#111418',
  '#8D6B4A',
  '#22C55E',
  '#EC4899',
  '#9CA3AF',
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
    // Keep the original ordering for existing Bots without a saved icon.
    // New Bots explicitly choose from ICON_SHAPES instead.
    shape: SUPPORTED_ICON_SHAPES[hash % SUPPORTED_ICON_SHAPES.length].id,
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

/** One Bot ID has one current face across delivery chips and execution UI.
 * Never match by display name: two independently owned Bots may share a name.
 */
export function currentBotIdentity(snapshot, directory = []) {
  if (!snapshot || typeof snapshot !== 'object') return null;
  const id = snapshot.id;
  const current = id == null || !Array.isArray(directory) ? null : directory.find((item) => String(item?.id) === String(id));
  return current || snapshot;
}

export function compactIcon(icon) {
  const parsed = parseIcon(icon);
  if (!parsed?.shape && !parsed?.color) return null;
  return {
    ...(parsed.shape ? { shape: parsed.shape } : {}),
    ...(parsed.color ? { color: parsed.color } : {}),
  };
}

export const BOT_CARD_FALLBACK = '和bot聊一聊吧';

function cardLine(value) {
  return String(value || '').replace(/\s+/g, ' ').trim().replace(/^#{1,6}\s+/, '').trim();
}

/** Newest non-empty assistant answer already on screen for the open bot. */
export function focusedBotReply({ runs, liveAnswer, liveDone } = {}) {
  if (liveDone) {
    const live = cardLine(liveAnswer);
    if (live) return live;
  }
  const list = Array.isArray(runs) ? runs : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const text = cardLine(list[i]?.answer);
    if (text) return text;
  }
  return '';
}

/** Hover card copy: latest reply, then persona, then a fixed fallback. */
export function botBlurb(bot) {
  const reply = cardLine(bot?.latest_reply);
  if (reply) return reply;
  const persona = cardLine(bot?.persona || bot?.greeting || bot?.description || '');
  if (persona) return persona;
  return translate('bot.cardFallback');
}

function srgbChannel(value) {
  const channel = value / 255;
  return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
}

/** Pick white or near-black text so a user bubble stays readable on `--face`. */
export function inkOnColor(color) {
  const hex = String(color || '').trim();
  if (!COLOR_RE.test(hex)) return '#FFFFFF';
  const r = Number.parseInt(hex.slice(1, 3), 16);
  const g = Number.parseInt(hex.slice(3, 5), 16);
  const b = Number.parseInt(hex.slice(5, 7), 16);
  const lum = 0.2126 * srgbChannel(r) + 0.7152 * srgbChannel(g) + 0.0722 * srgbChannel(b);
  const contrastWhite = 1.05 / (lum + 0.05);
  // Saturated avatar colors keep light text once white clears the UI floor.
  // Lighter faces (yellow, white, bright teal) fall through to near-black.
  return contrastWhite >= 3 ? '#FFFFFF' : '#111418';
}

export function animationOffset(bot) {
  return `${(hashSeed(bot?.id ?? bot?.name) % 17) * 0.13}s`;
}

export function animationLean(bot) {
  const hash = hashSeed(bot?.id ?? bot?.name);
  return `${18 + (hash % 16)}deg`;
}

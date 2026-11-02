export const RAIL_MIN = 88;
export const RAIL_DEFAULT = 280;
export const RAIL_COLLAPSE_AT = 240;
export const RAIL_MAX = 400;
export const INVESTMENT_MAX = 530;
export const PANEL_STORAGE_KEY = 'mybot_panel_sizes_v1';
export const INVESTMENT_VISIBILITY_STORAGE_KEY = 'mybot_investment_visibility_v1';
export const MOBILE_BREAKPOINT = 720;
const CENTER_MIN = 360;
const CHAT_GUTTERS = 10;

const finite = (value) => typeof value === 'number' && Number.isFinite(value);
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

function browserStorage() { try { return globalThis.localStorage; } catch { return undefined; } }

export function readInvestmentVisibility(storage = browserStorage()) {
  const defaults = { desktop: true, mobile: false };
  try {
    const value = JSON.parse(storage?.getItem(INVESTMENT_VISIBILITY_STORAGE_KEY) || '{}');
    return Object.fromEntries(Object.entries(defaults).map(([mode, fallback]) => [mode, typeof value?.[mode] === 'boolean' ? value[mode] : fallback]));
  } catch { return defaults; }
}

export function writeInvestmentVisibility(mode, open, storage = browserStorage()) {
  if (!['desktop', 'mobile'].includes(mode) || typeof open !== 'boolean') return;
  try {
    const current = readInvestmentVisibility(storage);
    storage?.setItem(INVESTMENT_VISIBILITY_STORAGE_KEY, JSON.stringify({ ...current, [mode]: open }));
  } catch { /* A blocked preference store must not disable the toggle. */ }
}

export function pointerPanelWidth({ side, start, startX, clientX, minimum, maximum }) {
  const width = start + (clientX - startX) * (side === 'right' ? -1 : 1);
  return clamp(width, minimum, maximum);
}

export function normalizeRailWidth(value) {
  if (!finite(value) || value < RAIL_COLLAPSE_AT) return RAIL_MIN;
  return clamp(Math.round(value), RAIL_COLLAPSE_AT, RAIL_MAX);
}

/** Only the left rail has a release snap. Opening and closing are different
 * gestures: a short outward drag opens to 240; shrinking an open rail to that
 * threshold closes it. Never apply this normalization to live pointer moves. */
export function settlePanelWidth({ side, start, width, minimum, maximum }) {
  const raw = clamp(width, minimum, maximum);
  const bounded = Math.round(raw);
  if (side !== 'left') return bounded;
  if (start <= RAIL_MIN) {
    if (raw <= RAIL_MIN || maximum < RAIL_COLLAPSE_AT) return RAIL_MIN;
    return Math.max(RAIL_COLLAPSE_AT, bounded);
  }
  if (raw < start && raw <= RAIL_COLLAPSE_AT) return RAIL_MIN;
  return normalizeRailWidth(bounded);
}

export function investmentMinWidth(viewport) { return viewport <= 1000 ? 280 : 300; }

export function normalizeInvestmentWidth(value, minimum = 280) {
  return finite(value) ? clamp(Math.round(value), minimum, INVESTMENT_MAX) : minimum;
}

export function readPanelPreferences(storage) {
  try {
    const value = JSON.parse(storage?.getItem(PANEL_STORAGE_KEY) || '{}');
    return { left: finite(value?.left) ? normalizeRailWidth(value.left) : RAIL_DEFAULT, right: finite(value?.right) ? normalizeInvestmentWidth(value.right) : null };
  } catch { return { left: RAIL_DEFAULT, right: null }; }
}

export function writePanelPreferences(storage, preferences) {
  try {
    storage?.setItem(PANEL_STORAGE_KEY, JSON.stringify({ left: normalizeRailWidth(preferences.left), right: finite(preferences.right) ? normalizeInvestmentWidth(preferences.right) : null }));
  } catch { /* Storage restrictions must not disable resizing. */ }
}

/** Keep saved preferences separate from responsive dimensions; a smaller window
 * must not permanently overwrite a user's preferred desktop layout. */
export function fitPanels(preferences, viewport, rightOpen = false, previewSide = null) {
  const screen = finite(viewport) ? Math.max(0, viewport) : 1280;
  const compact = screen <= MOBILE_BREAKPOINT;
  const rightMin = investmentMinWidth(screen);
  const leftPreference = previewSide === 'left' && finite(preferences?.left)
    ? clamp(preferences.left, RAIL_MIN, RAIL_MAX) : normalizeRailWidth(preferences?.left);
  const rightPreference = normalizeInvestmentWidth(preferences?.right, rightMin);
  if (compact) return { left: leftPreference, right: rightPreference, leftMax: RAIL_MAX, rightMax: INVESTMENT_MAX, rightMin, compact };
  const availableLeft = Math.min(RAIL_MAX, screen - CENTER_MIN - CHAT_GUTTERS - (rightOpen ? rightMin : 0));
  const availableLeftMax = availableLeft < RAIL_COLLAPSE_AT ? RAIL_MIN : Math.floor(availableLeft);
  const left = previewSide === 'left' ? Math.min(leftPreference, availableLeftMax)
    : normalizeRailWidth(Math.min(leftPreference, availableLeftMax));
  const rightMax = Math.max(rightMin, Math.min(INVESTMENT_MAX, screen - left - CENTER_MIN - CHAT_GUTTERS));
  const right = Math.min(rightPreference, rightMax);
  // A drag may use free conversation space, but never borrow the other
  // sidebar's width and later resurrect its old saved size on pointer-up.
  const availableBesideRight = Math.min(RAIL_MAX, screen - CENTER_MIN - CHAT_GUTTERS - (rightOpen ? right : 0));
  const leftMax = availableBesideRight < RAIL_COLLAPSE_AT ? RAIL_MIN : Math.floor(availableBesideRight);
  return { left, right, leftMax, rightMax, rightMin, compact };
}

export function keyboardPanelWidth({ side, key, value, maximum, minimum }) {
  if (key === 'Home') return minimum;
  if (key === 'End') return maximum;
  if (key !== 'ArrowLeft' && key !== 'ArrowRight') return null;
  const delta = (key === 'ArrowRight' ? 1 : -1) * (side === 'right' ? -1 : 1) * 10;
  if (side === 'left') {
    if (delta > 0 && value === RAIL_MIN) return maximum >= RAIL_COLLAPSE_AT ? RAIL_COLLAPSE_AT : RAIL_MIN;
    return settlePanelWidth({ side, start: value, width: value + delta, minimum, maximum });
  }
  return clamp(value + delta, minimum, maximum);
}

export const RAIL_MIN = 88;
export const RAIL_COLLAPSE_AT = 240;
export const RAIL_MAX = 400;
export const INVESTMENT_MAX = 530;
export const PANEL_STORAGE_KEY = 'mybot_panel_sizes_v1';
export const MOBILE_BREAKPOINT = 720;
const CENTER_MIN = 360;

const finite = (value) => typeof value === 'number' && Number.isFinite(value);
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

export function pointerPanelWidth({ side, start, startX, clientX, minimum, maximum }) {
  const width = start + (clientX - startX) * (side === 'right' ? -1 : 1);
  return clamp(width, minimum, maximum);
}

export function normalizeRailWidth(value) {
  if (!finite(value) || value <= RAIL_COLLAPSE_AT) return RAIL_MIN;
  return clamp(Math.round(value), RAIL_COLLAPSE_AT + 1, RAIL_MAX);
}

export function investmentMinWidth(viewport) { return viewport <= 1000 ? 280 : 300; }

export function normalizeInvestmentWidth(value, minimum = 280) {
  return finite(value) ? clamp(Math.round(value), minimum, INVESTMENT_MAX) : minimum;
}

export function readPanelPreferences(storage) {
  try {
    const value = JSON.parse(storage?.getItem(PANEL_STORAGE_KEY) || '{}');
    return { left: normalizeRailWidth(value?.left), right: finite(value?.right) ? normalizeInvestmentWidth(value.right) : null };
  } catch { return { left: RAIL_MIN, right: null }; }
}

export function writePanelPreferences(storage, preferences) {
  try {
    storage?.setItem(PANEL_STORAGE_KEY, JSON.stringify({ left: normalizeRailWidth(preferences.left), right: finite(preferences.right) ? normalizeInvestmentWidth(preferences.right) : null }));
  } catch { /* Storage restrictions must not disable resizing. */ }
}

/** Keep saved preferences separate from responsive dimensions; a smaller window
 * must not permanently overwrite a user's preferred desktop layout. */
export function fitPanels(preferences, viewport, rightOpen = false) {
  const screen = finite(viewport) ? Math.max(0, viewport) : 1280;
  const compact = screen <= MOBILE_BREAKPOINT;
  const rightMin = investmentMinWidth(screen);
  const leftPreference = normalizeRailWidth(preferences?.left);
  const rightPreference = normalizeInvestmentWidth(preferences?.right, rightMin);
  if (compact) return { left: leftPreference, right: rightPreference, leftMax: RAIL_MAX, rightMax: INVESTMENT_MAX, rightMin, compact };
  const availableLeft = Math.min(RAIL_MAX, screen - CENTER_MIN - (rightOpen ? rightMin : 0));
  const leftMax = availableLeft <= RAIL_COLLAPSE_AT ? RAIL_MIN : Math.floor(availableLeft);
  const left = normalizeRailWidth(Math.min(leftPreference, leftMax));
  const rightMax = Math.max(rightMin, Math.min(INVESTMENT_MAX, screen - left - CENTER_MIN));
  const right = Math.min(rightPreference, rightMax);
  return { left, right, leftMax, rightMax, rightMin, compact };
}

export function keyboardPanelWidth({ side, key, value, maximum, minimum }) {
  if (key === 'Home') return minimum;
  if (key === 'End') return maximum;
  if (key !== 'ArrowLeft' && key !== 'ArrowRight') return null;
  const delta = (key === 'ArrowRight' ? 1 : -1) * (side === 'right' ? -1 : 1) * 10;
  if (side === 'left') {
    if (delta > 0 && value === RAIL_MIN) return maximum > RAIL_COLLAPSE_AT ? RAIL_COLLAPSE_AT + 1 : RAIL_MIN;
    return normalizeRailWidth(Math.min(maximum, value + delta));
  }
  return clamp(value + delta, minimum, maximum);
}

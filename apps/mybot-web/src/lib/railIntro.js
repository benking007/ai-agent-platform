/** Rail hover intro. Selection, route change, and drawer close must drop it. */

export function hoverFromTouch(event, touchLock = false) {
  if (touchLock) return true;
  const native = event?.nativeEvent || event;
  if (!native || typeof native !== 'object') return false;
  if (native.sourceCapabilities?.firesTouchEvents) return true;
  return native.pointerType === 'touch';
}

function sameIntro(intro, action) {
  return Boolean(
    intro
    && String(intro.id) === String(action.id)
    && intro.top === action.top
    && intro.left === action.left,
  );
}

/**
 * @param {{ intro: {id: string, top: number, left: number} | null, suppressId: string | null } | null} state
 * @param {{ type: string, id?: string, top?: number, left?: number, touch?: boolean, open?: boolean }} action
 */
export function applyRailIntro(state, action) {
  const current = state && typeof state === 'object'
    ? state
    : { intro: null, suppressId: null };
  const intro = current.intro ?? null;
  const suppressId = current.suppressId ?? null;
  let nextIntro = intro;
  let nextSuppress = suppressId;

  if (!action) return current;

  if (action.type === 'select') {
    nextIntro = null;
    nextSuppress = action.id == null || action.id === '' ? null : String(action.id);
  } else if (action.type === 'route' || action.type === 'touch') {
    nextIntro = null;
  } else if (action.type === 'drawer') {
    if (!action.open) nextIntro = null;
  } else if (action.type === 'show') {
    const suppressed = suppressId != null && String(suppressId) === String(action.id);
    if (action.touch) nextIntro = null;
    else if (!suppressed) {
      nextIntro = sameIntro(intro, action)
        ? intro
        : { id: action.id, top: action.top, left: action.left };
    }
  } else if (action.type === 'hide') {
    if (suppressId != null && String(suppressId) === String(action.id)) nextSuppress = null;
    if (intro && String(intro.id) === String(action.id)) nextIntro = null;
  }

  if (nextIntro === intro && nextSuppress === suppressId) return current;
  return { intro: nextIntro, suppressId: nextSuppress };
}

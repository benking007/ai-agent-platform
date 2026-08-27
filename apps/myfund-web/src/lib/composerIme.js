/** IME / caret helpers for CommandBar (contentEditable + native input). */

export function isImeComposing(e) {
  if (!e) return false;
  const native = e.nativeEvent || e;
  return Boolean(
    e.isComposing
    || native.isComposing
    || e.keyCode === 229
    || native.keyCode === 229,
  );
}

/** contentEditable 的 textContent 同步：组合中或已聚焦时不得写回 DOM。 */
export function shouldResetEditableText({ composing, isActiveElement }) {
  if (composing) return false;
  if (isActiveElement) return false;
  return true;
}

/**
 * 点到 editor 空白处才补焦点。
 * 已有拖选时绝不能 placeCaretEnd，否则选区被吞。
 */
export function shouldPlaceCaretOnEditorClick({ targetIsRoot, hasNonCollapsedSelectionInRoot }) {
  if (!targetIsRoot) return false;
  if (hasNonCollapsedSelectionInRoot) return false;
  return true;
}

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

/** contentEditable 的 textContent 同步：仅 IME 组合中不得写回 DOM。
 *  已聚焦不构成跳过理由：菜单选择/模板填充等程序化 value 推送必须同步进 DOM，
 *  否则 state 更新了、输入框视觉不变（点击不填充 bug 的根因）。 */
export function shouldResetEditableText({ composing }) {
  if (composing) return false;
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

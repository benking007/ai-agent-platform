/**
 * 空对话的第一条要留在英雄位（垂直居中），不要先换成底部对齐。
 * 底部那条 flex 占位会把短消息压到输入框上方，英雄一卸掉，视线中间就是一块白。
 * 已经有历史，或这段内容高出滚动区，才改回底部对齐。
 */
export function shouldPinThreadEnd({
  itemCount = 0,
  fromEmpty = false,
  hadHistory = false,
  overflows = false,
} = {}) {
  if (!itemCount) return false;
  if (hadHistory || overflows) return true;
  if (fromEmpty) return false;
  return true;
}

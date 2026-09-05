export const USER_MESSAGE_COLLAPSE_LINE_THRESHOLD = 6;
export const USER_MESSAGE_SUMMARY_LINES = 2;
export const CURRENT_TURN_STICKY_TOP_PX = 8;

export function getCurrentUserMessageIndex(messages = []) {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index]?.role === 'user') return index;
  }
  return -1;
}

export function isUserMessageOverflowing(
  scrollHeight,
  lineHeight,
  maxLines = USER_MESSAGE_COLLAPSE_LINE_THRESHOLD,
) {
  const contentHeight = Number(scrollHeight);
  const renderedLineHeight = Number(lineHeight);
  const lineLimit = Number(maxLines);
  if (
    !Number.isFinite(contentHeight)
    || !Number.isFinite(renderedLineHeight)
    || !Number.isFinite(lineLimit)
    || contentHeight <= 0
    || renderedLineHeight <= 0
    || lineLimit <= 0
  ) {
    return false;
  }
  return contentHeight > renderedLineHeight * lineLimit + 1;
}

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

/** 离底部小于这个距离就继续贴底。Chat 里原来写死的 96。 */
export const STREAM_STICK_PX = 96;

export function streamDistanceFromBottom({
  scrollTop = 0,
  clientHeight = 0,
  scrollHeight = 0,
} = {}) {
  const top = Number(scrollTop);
  const viewport = Number(clientHeight);
  const content = Number(scrollHeight);
  if (![top, viewport, content].every(Number.isFinite)) return Number.NaN;
  return content - top - viewport;
}

export function isStreamNearBottom(metrics, threshold = STREAM_STICK_PX) {
  const distance = streamDistanceFromBottom(metrics);
  const tolerance = Number(threshold);
  if (!Number.isFinite(distance) || !Number.isFinite(tolerance)) return false;
  return distance < Math.max(0, tolerance);
}

export function shouldShowScrollToBottom(metrics, threshold = STREAM_STICK_PX) {
  const viewport = Number(metrics?.clientHeight);
  const content = Number(metrics?.scrollHeight);
  const distance = streamDistanceFromBottom(metrics);
  const tolerance = Number(threshold);
  if (![viewport, content, distance, tolerance].every(Number.isFinite)) return false;
  if (content - viewport <= 1) return false;
  return distance >= Math.max(0, tolerance);
}

const SCROLLABLE_OVERFLOW_Y = /^(auto|scroll|overlay)$/;

/** Nearest ancestor between node and boundary that can scroll vertically on its own. */
export function findVerticalScrollConsumer(node, boundary) {
  if (!(node instanceof Element) || !(boundary instanceof Element)) return null;
  for (let el = node; el && el !== boundary; el = el.parentElement) {
    if (!(el instanceof HTMLElement)) continue;
    const { overflowY } = getComputedStyle(el);
    if (!SCROLLABLE_OVERFLOW_Y.test(overflowY)) continue;
    if (el.scrollHeight - el.clientHeight > 1) return el;
  }
  return null;
}

/** @returns {boolean} whether delta was applied */
export function applyRelayedWheelDelta(scrollTarget, deltaY) {
  const top = Number(scrollTarget?.scrollTop);
  const clientHeight = Number(scrollTarget?.clientHeight);
  const scrollHeight = Number(scrollTarget?.scrollHeight);
  const delta = Number(deltaY);
  if (![top, clientHeight, scrollHeight, delta].every(Number.isFinite) || delta === 0) return false;

  const maxTop = scrollHeight - clientHeight;
  if (maxTop <= 1) return false;

  const atTop = top <= 0;
  const atBottom = top >= maxTop - 1;
  if (delta < 0 && atTop) return false;
  if (delta > 0 && atBottom) return false;

  scrollTarget.scrollTop = Math.min(maxTop, Math.max(0, top + delta));
  return true;
}

/**
 * The conversation scrolls in `.stream`, but the composer, name chip, and side
 * gutters live in `.chat-main` as siblings. Wheel over those regions never
 * reaches the stream unless we relay it.
 */
export function relayWheelToScrollTarget(event, scrollTarget, boundary) {
  if (!scrollTarget || !boundary || !(event?.target instanceof Node)) return false;
  if (!boundary.contains(event.target)) return false;
  if (scrollTarget.contains(event.target)) return false;

  const consumer = findVerticalScrollConsumer(event.target, boundary);
  if (consumer && consumer !== scrollTarget) return false;

  if (!applyRelayedWheelDelta(scrollTarget, event.deltaY)) return false;

  event.preventDefault();
  return true;
}

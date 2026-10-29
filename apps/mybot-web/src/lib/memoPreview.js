/** 有注入块且占用达到硬顶的 80% 时，记忆页才出整理提醒。 */

export function memoLoadNearlyFull(preview) {
  if (!preview || preview.empty) return false;
  if (!String(preview.text || '').trim()) return false;
  const charCap = Number(preview.char_cap);
  const charCount = Number(preview.char_count);
  if (!Number.isFinite(charCap) || charCap <= 0) return false;
  if (!Number.isFinite(charCount) || charCount <= 0) return false;
  return charCount / charCap >= 0.8;
}

/** Clipboard helper (aligned with myfund shareLogic). */
export async function copyTextToClipboard(text, options = {}) {
  const value = String(text ?? '');
  const clipboard = options.clipboard
    || (typeof navigator !== 'undefined' ? navigator.clipboard : null);
  if (clipboard?.writeText) {
    try {
      await clipboard.writeText(value);
      return true;
    } catch {
      // fallback below
    }
  }
  const doc = options.document || (typeof document !== 'undefined' ? document : null);
  if (!doc?.body) return false;
  const area = doc.createElement('textarea');
  area.value = value;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.left = '-9999px';
  doc.body.appendChild(area);
  area.select();
  try {
    const ok = typeof doc.execCommand === 'function' ? doc.execCommand('copy') : false;
    return !!ok;
  } catch {
    return false;
  } finally {
    area.remove();
  }
}

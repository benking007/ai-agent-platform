/** Keep modal keyboard behavior deterministic without coupling it to React. */
export function handleDialogKey(event, container, onClose, activeElement = globalThis.document?.activeElement) {
  if (event.key === 'Escape' && !event.isComposing) {
    event.preventDefault();
    event.stopPropagation();
    onClose();
    return true;
  }
  if (event.key !== 'Tab' || !container) return false;
  const candidates = [...container.querySelectorAll('button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex="0"]')]
    .filter((node) => !node.closest('[hidden], [inert]') && node.getClientRects().length);
  if (!candidates.length) { event.preventDefault(); container.focus(); return true; }
  const first = candidates[0];
  const last = candidates[candidates.length - 1];
  if (!container.contains(activeElement) || (event.shiftKey && activeElement === first)) {
    event.preventDefault();
    (event.shiftKey ? last : first).focus();
    return true;
  }
  if (!event.shiftKey && activeElement === last) { event.preventDefault(); first.focus(); return true; }
  return false;
}

export function isDialogBackdrop(event) { return event.target === event.currentTarget; }

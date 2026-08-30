const STATUS_KINDS = new Set(['running', 'done', 'failed', 'stopped']);

export function sessionIndicatorKind(item = {}) {
  if (item.is_automation) return 'hollow';
  const status = item.status;
  if (STATUS_KINDS.has(status)) return status;
  return 'dot';
}

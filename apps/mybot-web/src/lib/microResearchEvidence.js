function sameValue(left, right) {
  if (left === right) return true;
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
  if (Array.isArray(left) !== Array.isArray(right)) return false;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every((key) => Object.hasOwn(right, key) && sameValue(left[key], right[key]));
}

// A source receipt proves that one public read succeeded, not that every
// displayed financial value or business interpretation has been verified.
export function microSourceWasRead(need, report) {
  if (!['public_web', 'admin_mcp'].includes(need?.kind) || need.status === 'unsupported') return false;
  const method = need.method || (need.kind === 'public_web' ? 'web_read' : 'mcp_read');
  return (Array.isArray(report?.sources) ? report.sources : []).some((receipt) => (
    receipt.method === method
    && receipt.scope === 'read_only_source'
    && /^[a-f0-9]{64}$/i.test(receipt.result_fingerprint || '')
    && Object.entries(need.source || {}).every(([key, value]) => sameValue(value, receipt.source?.[key]))
  ));
}

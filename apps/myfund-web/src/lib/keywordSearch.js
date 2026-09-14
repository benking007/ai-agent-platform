/** Every whitespace-separated term must match some searchable catalog field. */
export function matchesKeyword(item, query = '') {
  const terms = String(query ?? '').normalize('NFKC').toLowerCase().trim().split(/\s+/).filter(Boolean);
  const fields = [item?.labelZh, item?.labelEn, item?.key, ...(Array.isArray(item?.keywords) ? item.keywords : [])]
    .filter((value) => typeof value === 'string').map((value) => value.normalize('NFKC').toLowerCase());
  return terms.every((term) => fields.some((field) => field.includes(term)));
}

export function searchKeywords(items, query = '') {
  return (Array.isArray(items) ? items : []).filter((item) => matchesKeyword(item, query)).slice(0, 20);
}

export function factorWindows(item) {
  const values = Array.isArray(item?.window) ? item.window : String(item?.window ?? '').split('/');
  return [...new Set(values.map(String).map((value) => value.trim()).filter(Boolean))];
}

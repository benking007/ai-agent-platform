const SHANGHAI = 'Asia/Shanghai';

function shanghaiDate(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  let iso = raw.includes('T') ? raw : raw.replace(' ', 'T');
  if (!/(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(iso)) iso += 'Z';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: SHANGHAI,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date);
}

export function libraryDayLabel(createdAt, now = new Date()) {
  const key = shanghaiDate(createdAt);
  if (!key) return '';
  const today = shanghaiDate(now.toISOString());
  const yesterday = shanghaiDate(new Date(now.getTime() - 24 * 60 * 60 * 1000).toISOString());
  if (key === today) return '今天';
  if (key === yesterday) return '昨天';
  return key;
}

export function groupLibraryByDay(items, now = new Date()) {
  const groups = [];
  const index = new Map();
  for (const item of items || []) {
    const label = libraryDayLabel(item?.created_at, now) || '更早';
    let group = index.get(label);
    if (!group) {
      group = { label, items: [] };
      index.set(label, group);
      groups.push(group);
    }
    group.items.push(item);
  }
  return groups;
}

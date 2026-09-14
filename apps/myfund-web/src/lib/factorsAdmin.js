const DESCRIPTION_PREVIEW_CHARS = 44;

function stringValue(value) {
  return value == null ? '' : String(value).trim();
}

function uniqueStrings(values) {
  return [...new Set(values.map(stringValue).filter(Boolean))];
}

export function normalizeFactor(item = {}) {
  const source = stringValue(item.source);
  const fallbackSource = stringValue(item.fallback_source);
  const sources = uniqueStrings([
    ...(Array.isArray(item.sources) ? item.sources : []),
    source,
    fallbackSource,
  ]);
  const asOfNote = stringValue(item.as_of_note);
  const fallbackNote = stringValue(item.local_fallback?.note);

  return {
    ...item,
    display_name: stringValue(item.display_name),
    factor_key: stringValue(item.factor_key),
    description: stringValue(item.description),
    source,
    fallback_source: fallbackSource,
    sources,
    factor_type: stringValue(item.factor_type),
    category: stringValue(item.category) || stringValue(item.factor_type),
    enabled: item.enabled === true || item.enabled === 1 || item.enabled === '1',
    as_of: stringValue(item.as_of),
    as_of_note: asOfNote,
    methodology_note: [asOfNote, fallbackNote].filter(Boolean).join('\n'),
  };
}

export function normalizeFactors(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) {
    throw new Error(
      translateLabel
        ? translateLabel('admin.factorResponseInvalid')
        : 'Invalid factor catalog response',
    );
  }
  return items.map(normalizeFactor);
}

export function filterFactors(items, { query = '', source = '', type = '' } = {}) {
  const wantedQuery = stringValue(query).toLocaleLowerCase();
  const wantedSource = stringValue(source).toLocaleLowerCase();
  const wantedType = stringValue(type).toLocaleLowerCase();

  return (Array.isArray(items) ? items : []).filter((item) => {
    const normalized = normalizeFactor(item);
    const searchable = [
      normalized.display_name,
      normalized.display_name_en,
      normalized.factor_key,
      normalized.description,
      normalized.description_en,
      ...(Array.isArray(normalized.aliases) ? normalized.aliases : []),
      ...(Array.isArray(normalized.aliases_en) ? normalized.aliases_en : []),
    ].join('\n').toLocaleLowerCase();
    const sources = normalized.sources.map((value) => value.toLocaleLowerCase());
    const types = [normalized.category, normalized.factor_type]
      .map((value) => value.toLocaleLowerCase());
    return (!wantedQuery || searchable.includes(wantedQuery))
      && (!wantedSource || sources.includes(wantedSource))
      && (!wantedType || types.includes(wantedType));
  });
}

export function factorCategories(items) {
  return uniqueStrings((Array.isArray(items) ? items : []).map((item) => item.category))
    .sort((left, right) => left.localeCompare(right, 'zh-CN'));
}

export function factorDescriptionPreview(value, maxChars = DESCRIPTION_PREVIEW_CHARS) {
  const chars = [...stringValue(value)];
  if (chars.length <= maxChars) return { text: chars.join(''), truncated: false };
  return { text: `${chars.slice(0, maxChars).join('')}…`, truncated: true };
}

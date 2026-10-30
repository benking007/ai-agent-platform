function parsedPublicUrl(value) {
  const text = String(value || '').trim();
  if (!/^https?:\/\//i.test(text) || /[\u0000-\u0020\u007f\\]/.test(text)) return null;
  try {
    const url = new URL(text);
    if (url.username || url.password) return null;
    let path = url.pathname;
    for (let pass = 0; pass < 3; pass += 1) {
      const decoded = decodeURIComponent(path);
      if (decoded === path) break;
      path = decoded;
    }
    if (/\/(?:api|uploads)(?:\/|$)/i.test(path)) return null;
    return url;
  } catch {
    return null;
  }
}

export function publicShareLinkUrl(value) {
  const text = String(value || '').trim();
  if (/^#[^\s\u0000-\u001f]*$/.test(text)) return text;
  if (/^mailto:[^\s<>\u0000-\u001f]+$/i.test(text)) return text;
  return parsedPublicUrl(text)?.href || '';
}

export function publicShareImageUrl(_value) {
  // A Page share publishes text, not attachments or remotely fetched assets.
  // Never load images: even an external HTTPS URL can be a tracking pixel or
  // point at a private resource. The renderer preserves the image's alt text.
  return '';
}

export function publicShareUrlTransform(value, key) {
  return key === 'src' ? publicShareImageUrl(value) : publicShareLinkUrl(value);
}

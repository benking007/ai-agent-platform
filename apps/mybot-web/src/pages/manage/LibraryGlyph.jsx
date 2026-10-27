const BADGES = {
  markdown: { label: 'MD', tone: 'md' },
  pdf: { label: 'PDF', tone: 'pdf' },
  doc: { label: 'DOC', tone: 'word' },
  docx: { label: 'DOCX', tone: 'word' },
  xls: { label: 'XLS', tone: 'sheet' },
  xlsx: { label: 'XLSX', tone: 'sheet' },
  text: { label: 'TXT', tone: 'text' },
  csv: { label: 'CSV', tone: 'csv' },
  json: { label: 'JSON', tone: 'json' },
  file: { label: 'FILE', tone: 'file' },
};

function DocShape() {
  return (
    <svg viewBox="0 0 36 36" width="36" height="36" aria-hidden="true">
      <path d="M9 4.5h12.5L28 11v19.2a2.3 2.3 0 0 1-2.3 2.3H9A2.3 2.3 0 0 1 6.7 30.2V6.8A2.3 2.3 0 0 1 9 4.5z" />
      <path d="M21.2 4.8V11H28" />
    </svg>
  );
}

export default function LibraryGlyph({ type, thumbUrl, title }) {
  if (type === 'image' && thumbUrl) {
    return <img className="library-thumb" src={thumbUrl} alt="" />;
  }
  if (type === 'link') {
    return (
      <span className="library-badge tone-link" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="20" height="20">
          <circle cx="12" cy="12" r="8" />
          <path d="M4 12h16M12 4c2.4 2.6 2.4 13.4 0 16M12 4c-2.4 2.6-2.4 13.4 0 16" />
        </svg>
      </span>
    );
  }
  if (type === 'image') {
    return (
      <span className="library-badge tone-file" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="20" height="20">
          <rect x="4" y="5" width="16" height="14" rx="2" />
          <path d="m7 15 3.2-3.2a1 1 0 0 1 1.4 0L16 16" />
          <circle cx="9" cy="9" r="1" />
        </svg>
      </span>
    );
  }
  const badge = BADGES[type] || BADGES.file;
  return (
    <span className={`library-badge tone-${badge.tone}`} title={title || undefined} aria-hidden="true">
      <DocShape />
      <span className="library-badge-label">{badge.label}</span>
    </span>
  );
}

export default function QuoteRow({ item, onDelete, onSelect, active = false }) {
  const pct = Number(item.changePct ?? 0);
  const isUp = pct >= 0;
  const price = item.price !== undefined && item.price !== null ? Number(item.price).toFixed(2) : '—';

  return (
    <div
      className={`quote-row${active ? ' active' : ''}${onSelect ? ' clickable' : ''}`}
      onClick={onSelect}
      role={onSelect ? 'button' : undefined}
      tabIndex={onSelect ? 0 : undefined}
      onKeyDown={onSelect ? (e) => e.key === 'Enter' && onSelect() : undefined}
    >
      <div className="quote-main">
        <span className="quote-name">{item.name || '—'}</span>
        <span className="quote-code">{item.code || ''}</span>
      </div>
      <span className="quote-price">{price}</span>
      <span className={`pill-${isUp ? 'up' : 'down'}`}>
        {isUp ? '▲' : '▼'} {isUp ? '+' : ''}
        {pct.toFixed(2)}%
      </span>
      {onDelete && (
        <button
          className="quote-del"
          onClick={(e) => {
            e.stopPropagation();
            onDelete();
          }}
          title="从自选列表删除"
          aria-label={`删除 ${item.name || item.code}`}
        >
          ×
        </button>
      )}
    </div>
  );
}

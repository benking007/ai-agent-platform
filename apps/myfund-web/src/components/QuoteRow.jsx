/**
 * 自选列表行：名称 + 代码 + 现价 + 涨跌幅（涨绿跌红）
 * item: { id?, name, code, price, changePct }
 * onDelete?: 传入则在行尾渲染删除按钮（仅后端条目带 id 时提供）
 */
export default function QuoteRow({ item, onDelete }) {
  const pct = Number(item.changePct ?? 0);
  const isUp = pct >= 0;
  const price = item.price !== undefined && item.price !== null ? Number(item.price).toFixed(2) : '—';

  return (
    <div className="quote-row">
      <div className="quote-main">
        <span className="quote-name">{item.name || '—'}</span>
        <span className="quote-code">{item.code || ''}</span>
      </div>
      <span className="quote-price">{price}</span>
      <span className={`pill-${isUp ? 'up' : 'down'}`}>
        {isUp ? '+' : ''}
        {pct.toFixed(2)}%
      </span>
      {onDelete && (
        <button
          className="quote-del"
          onClick={onDelete}
          title="从自选列表删除"
          aria-label={`删除 ${item.name || item.code}`}
        >
          ×
        </button>
      )}
    </div>
  );
}

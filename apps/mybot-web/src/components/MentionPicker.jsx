export default function MentionPicker({ items, activeIndex = 0, onPick, onHover }) {
  const list = Array.isArray(items) ? items : [];
  if (!list.length) return null;
  return (
    <div className="mention-picker" role="listbox" aria-label="提及">
      {list.map((item, index) => {
        const token = String(item.token || '');
        const label = String(item.label || '').trim();
        const showLabel = label && label.toLowerCase() !== token.toLowerCase();
        return (
          <button
            key={`${item.kind}-${token}-${item.id || index}`}
            type="button"
            role="option"
            aria-selected={index === activeIndex}
            className={index === activeIndex ? 'mention-option on' : 'mention-option'}
            onMouseDown={(event) => {
              event.preventDefault();
              onPick?.(item);
            }}
            onMouseEnter={() => onHover?.(index)}
          >
            <span className="mention-option-token">@{token}</span>
            {showLabel ? <span className="mention-option-label">{label}</span> : null}
          </button>
        );
      })}
    </div>
  );
}

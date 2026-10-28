import BotFace from './BotFace.jsx';

const CONNECTOR_MARKS = {
  docling: { color: '#0F766E', glyph: 'D' },
  tavily: { color: '#2563EB', glyph: 'T' },
  gmail: { color: '#EA4335', glyph: 'G' },
  notion: { color: '#191919', glyph: 'N' },
  github: { color: '#24292F', glyph: 'G' },
  google: { color: '#1A73E8', glyph: 'D' },
  dingdoc: { color: '#1677FF', glyph: '钉' },
};

function ConnectorMark({ slug }) {
  const mark = CONNECTOR_MARKS[slug] || { color: '#667085', glyph: '@' };
  return (
    <span className="mention-mark" style={{ background: mark.color }} aria-hidden="true">
      {mark.glyph}
    </span>
  );
}

function MentionMark({ item }) {
  if (item.kind === 'connector') return <ConnectorMark slug={item.slug} />;
  if (item.generic) {
    return (
      <span className="mention-mark mention-mark-generic" aria-hidden="true">@</span>
    );
  }
  return (
    <BotFace
      bot={{ id: item.id, name: item.name || item.token, icon: item.icon }}
      size="sm"
      animated={false}
    />
  );
}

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
            <MentionMark item={item} />
            <span className="mention-option-name">{token}</span>
            {showLabel ? <span className="mention-option-label">{label}</span> : null}
          </button>
        );
      })}
    </div>
  );
}

import BotFace from './BotFace.jsx';
import { useEffect, useRef } from 'react';
import { useTranslation } from './PreferencesProvider.jsx';

function MentionMark({ item }) {
  return (
    <BotFace
      bot={{ id: item.id, name: item.name || item.token, icon: item.icon }}
      size="sm"
      animated={false}
    />
  );
}

export default function MentionPicker({ items, activeIndex = 0, onPick, onHover, panelRef }) {
  const { t } = useTranslation();
  const fallbackRef = useRef(null);
  const root = panelRef || fallbackRef;
  const list = Array.isArray(items) ? items : [];
  const activeId = list[activeIndex]?.id;
  useEffect(() => {
    root.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [activeIndex, activeId, root]);
  if (!list.length) return null;
  return (
    <div
      className="mention-picker"
      role="listbox"
      aria-label={t('chat.mention')}
      ref={root}
      onMouseDown={(event) => {
        event.preventDefault();
      }}
    >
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

import { useId, useRef, useState } from 'react';
import { useTranslation } from '../lib/i18n.js';
import { searchKeywords } from '../lib/keywordSearch.js';
import { bilingualNames } from '../lib/workflowScheduler.js';

function BilingualName({ zh, en, fallback, language, strong = true }) {
  const { primary, secondary } = bilingualNames({ zh, en, fallback }, language);
  const title = strong ? <strong>{primary}</strong> : primary;
  return <>{title}{secondary ? <span>{secondary}</span> : null}</>;
}

/** Controlled selection; query text never becomes a catalog key. */
export default function KeywordPicker({
  items, value, onChange, label, secondary, groupOf, groupLabel, optionClassName, footer, limit = 20,
}) {
  const { t, language } = useTranslation();
  const id = useId();
  const input = useRef(null);
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const results = searchKeywords(items, query, limit);
  const select = (item) => {
    onChange?.({ key: item.key, label: item.labelZh, labelEn: item.labelEn });
    setQuery(''); setOpen(false); setActive(0);
  };
  const chip = value?.key ? bilingualNames({
    zh: value.label, en: value.labelEn, fallback: value.key,
  }, language) : null;
  return <div className="keyword-picker workflow-designer-field" onBlur={(event) => {
    if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }}>
    <label htmlFor={id}>{label}</label>
    {chip && <div className="keyword-picker-chip" aria-label={t('autoEditor.selected')}>
      <span><strong>{chip.primary}</strong>{chip.secondary ? <small>{chip.secondary}</small> : null}</span>
      <button type="button" aria-label={`${t('autoEditor.clearSelection')}: ${label}`} onClick={() => {
        onChange?.(null); setQuery(''); setActive(0); input.current?.focus();
      }}>×</button>
    </div>}
    <input ref={input} id={id} role="combobox" autoComplete="off" value={query}
      placeholder={t('autoEditor.searchPlaceholder')} aria-expanded={open} aria-autocomplete="list"
      aria-controls={`${id}-list`} aria-describedby={`${id}-hint`}
      aria-activedescendant={open && results[active] ? `${id}-option-${active}` : undefined}
      onFocus={() => setOpen(true)}
      onChange={(event) => { setQuery(event.target.value); setOpen(true); setActive(0); }}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === 'Escape') { event.preventDefault(); setOpen(false); }
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault(); setOpen(true);
          const next = !open ? 0 : (active + (event.key === 'ArrowDown' ? 1 : -1) + results.length) % (results.length || 1);
          setActive(next);
          document.getElementById(`${id}-option-${next}`)?.scrollIntoView({ block: 'nearest' });
        }
        if (event.key === 'Enter' && open) {
          event.preventDefault(); if (results[active]) select(results[active]);
        }
      }} />
    <small id={`${id}-hint`}>{t('autoEditor.searchHint')}</small>
    {open && <div className="keyword-picker-dropdown">
      <ul id={`${id}-list`} role="listbox" aria-label={label}>
        {results.flatMap((item, index) => {
          const group = groupOf?.(item);
          const prevGroup = index > 0 ? groupOf?.(results[index - 1]) : undefined;
          const header = group && group !== prevGroup
            ? <li key={`group:${group}`} role="presentation" className="keyword-picker-group">
                {groupLabel?.(group) || group}
              </li>
            : null;
          const extra = secondary?.(item);
          const names = bilingualNames({ zh: item.labelZh, en: item.labelEn, fallback: item.key }, language);
          const option = <li key={item.key} id={`${id}-option-${index}`} role="option"
            className={optionClassName?.(item) || undefined}
            aria-label={names.secondary
              ? t('workflowNode.bilingualPair', { primary: names.primary, secondary: names.secondary })
              : names.primary}
            aria-selected={active === index} onMouseDown={(event) => event.preventDefault()}
            onMouseMove={() => setActive(index)} onClick={() => select(item)}>
            <BilingualName zh={item.labelZh} en={item.labelEn} fallback={item.key} language={language} />
            {extra ? <small>{extra}</small> : null}
          </li>;
          return header ? [header, option] : [option];
        })}
      </ul>
      {!results.length && <p role="status">{t('autoEditor.searchEmpty')}</p>}
      {footer}
    </div>}
  </div>;
}

import FactorPickerModal from './FactorPickerModal.jsx';
import {
  FACTOR_COMMAND_MENU_ID,
  SUBAGENT_COMMAND_MENU_ID,
} from '../hooks/useChatComposerMenus.js';
import { FACTOR_PRESENTATION, factorBilingualLabels } from '../lib/factorComposer.js';
import { useTranslation } from '../lib/i18n.js';

function factorMenuDescription(factor, t) {
  const key = FACTOR_PRESENTATION[factor.factor_key]?.summaryKey;
  return (key ? t(key) : '') || factor.description || t('chat.factorDescriptionFallback');
}

function AtCommandIcon({ automation = false }) {
  return (
    <span className="chat-at-command-icon" aria-hidden="true">
      {automation ? (
        <svg viewBox="0 0 20 20" fill="none">
          <path d="M10 3.25v13.5M3.25 10h13.5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
        </svg>
      ) : (
        <svg viewBox="0 0 20 20" fill="none">
          <circle cx="10" cy="8" r="3.25" stroke="currentColor" strokeWidth="1.5" />
          <path d="M4.4 16c.8-2.45 2.67-3.68 5.6-3.68s4.8 1.23 5.6 3.68" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      )}
    </span>
  );
}

function FactorCommandIcon({ more = false }) {
  return (
    <span className="chat-at-command-icon chat-factor-command-icon" aria-hidden="true">
      {more ? (
        <svg viewBox="0 0 20 20" fill="none">
          <circle cx="5" cy="10" r="1.4" fill="currentColor" />
          <circle cx="10" cy="10" r="1.4" fill="currentColor" />
          <circle cx="15" cy="10" r="1.4" fill="currentColor" />
        </svg>
      ) : <span>#</span>}
    </span>
  );
}

function selectOnMouseDown(event, select) {
  if (event.button !== 0) return;
  event.preventDefault();
  select();
}

function selectOnKeyboardClick(event, select) {
  if (event.detail === 0) select();
}

export default function ComposerMenus({ menus }) {
  const { t, language } = useTranslation();
  const {
    commandMenuItems,
    commandMenuOpen,
    commandMenuRef,
    factorCatalog,
    factorHints,
    factorMenuOpen,
    factorMenuRef,
    factorPickerOpen,
    menuMaxHeight = null,
    menuPlacement = 'up',
    resolvedActiveCommandIndex,
    resolvedActiveFactorIndex,
    closeFactorPicker,
    openFactorPicker,
    selectCommandMenuItem,
    selectFactor,
    setActiveCommandIndex,
    setActiveFactorIndex,
  } = menus;
  const menuClassName = `chat-at-command-menu is-${menuPlacement}`;
  const menuStyle = menuMaxHeight === null
    ? undefined
    : { '--composer-menu-max-height': `${menuMaxHeight}px` };

  return (
    <>
      {factorMenuOpen && (
        <div
          ref={factorMenuRef}
          id={FACTOR_COMMAND_MENU_ID}
          className={`${menuClassName} chat-factor-command-menu`}
          style={menuStyle}
          data-testid="chat-factor-command-menu"
          role="listbox"
          aria-label={t('chat.factorMenu')}
        >
          <div className="chat-factor-command-list" data-testid="chat-factor-command-list">
            {factorHints.map((factor, index) => {
              const labels = factorBilingualLabels(factor, language);
              const description = labels.primaryDescription || factorMenuDescription(factor, t);
              const optionId = `${FACTOR_COMMAND_MENU_ID}-option-${index}`;
              return (
                <button
                  key={factor.factor_key}
                  id={optionId}
                  type="button"
                  tabIndex={-1}
                  className={`chat-at-command-option chat-factor-command-option${index === resolvedActiveFactorIndex ? ' is-active' : ''}`}
                  data-factor-index={index}
                  data-testid={`chat-factor-command-${factor.factor_key}`}
                  role="option"
                  aria-selected={index === resolvedActiveFactorIndex}
                  onMouseEnter={() => setActiveFactorIndex(index)}
                  onMouseDown={(event) => selectOnMouseDown(event, () => selectFactor(factor))}
                  onClick={(event) => selectOnKeyboardClick(event, () => selectFactor(factor))}
                >
                  <FactorCommandIcon />
                  <span className="chat-at-command-copy">
                    <span className="chat-at-command-heading">
                      <span className="chat-at-command-title">
                        {labels.primaryName}
                        {labels.secondaryName ? (
                          <span className="chat-factor-command-title-alt"> {labels.secondaryName}</span>
                        ) : null}
                      </span>
                      <span className="chat-at-command-name">#{factor.factor_key}</span>
                    </span>
                    <span className="chat-at-command-description" title={description}>{description}</span>
                  </span>
                </button>
              );
            })}
          </div>
          <button
            id={`${FACTOR_COMMAND_MENU_ID}-more`}
            type="button"
            tabIndex={-1}
            className={`chat-at-command-option chat-factor-command-option chat-factor-more${resolvedActiveFactorIndex === factorHints.length ? ' is-active' : ''}`}
            data-factor-index={factorHints.length}
            data-testid="chat-factor-command-more"
            role="option"
            aria-selected={resolvedActiveFactorIndex === factorHints.length}
            onMouseEnter={() => setActiveFactorIndex(factorHints.length)}
            onMouseDown={(event) => selectOnMouseDown(event, openFactorPicker)}
            onClick={(event) => selectOnKeyboardClick(event, openFactorPicker)}
          >
            <FactorCommandIcon more />
            <span className="chat-at-command-copy">
              <span className="chat-at-command-title">{t('chat.moreFactors')}</span>
              <span className="chat-at-command-description">{t('chat.moreFactorsDescription')}</span>
            </span>
          </button>
        </div>
      )}
      {commandMenuOpen && (
        <div
          ref={commandMenuRef}
          id={SUBAGENT_COMMAND_MENU_ID}
          className={menuClassName}
          style={menuStyle}
          data-testid="chat-at-command-menu"
          role="listbox"
          aria-label={t('chat.commandMenu')}
        >
          {commandMenuItems.map((item, index) => {
            const title = item.display_name || item.name;
            const description = item.description || t('chat.subagentCommandFallback');
            const optionId = `${SUBAGENT_COMMAND_MENU_ID}-option-${index}`;
            return (
              <button
                key={`${item.kind}-${item.name}`}
                id={optionId}
                type="button"
                tabIndex={-1}
                className={`chat-at-command-option${index === resolvedActiveCommandIndex ? ' is-active' : ''}${item.kind === 'automation' ? ' is-automation' : ''}`}
                data-command-index={index}
                data-testid={`chat-at-command-${item.name}`}
                role="option"
                aria-selected={index === resolvedActiveCommandIndex}
                onMouseEnter={() => setActiveCommandIndex(index)}
                onMouseDown={(event) => selectOnMouseDown(event, () => selectCommandMenuItem(item))}
                onClick={(event) => selectOnKeyboardClick(event, () => selectCommandMenuItem(item))}
              >
                <AtCommandIcon automation={item.kind === 'automation'} />
                <span className="chat-at-command-copy">
                  <span className="chat-at-command-heading">
                    <span className="chat-at-command-title">{title}</span>
                    <span className="chat-at-command-name">@{item.name}</span>
                  </span>
                  <span className="chat-at-command-description" title={description}>{description}</span>
                </span>
              </button>
            );
          })}
        </div>
      )}
      {factorPickerOpen ? (
        <FactorPickerModal
          factors={factorCatalog}
          onClose={closeFactorPicker}
          onSelect={selectFactor}
        />
      ) : null}
    </>
  );
}

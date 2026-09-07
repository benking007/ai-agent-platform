import { useCallback, useEffect, useRef, useState } from 'react';
import { chatApi, factorsApi } from '../api/client.js';
import {
  applySubagentHint,
  getSubagentHintFragment,
  matchSubagentHints,
  moveSubagentHintSelection,
} from '../lib/chatAnswerStream.js';
import {
  FALLBACK_FACTORS,
  composerSegmentsToText,
  getFactorHintFragment,
  insertFactorSegment,
  matchFactorHints,
  normalizeFactorCatalog,
  updateTrailingTextSegment,
} from '../lib/factorComposer.js';
import { useTranslation } from '../lib/i18n.js';

export const SUBAGENT_COMMAND_MENU_ID = 'chat-subagent-command-menu';
export const FACTOR_COMMAND_MENU_ID = 'chat-factor-command-menu';
export const FALLBACK_FACTOR_CATALOG = normalizeFactorCatalog({ items: FALLBACK_FACTORS });

let subagentCatalogPromise;
let factorCatalogPromise;

function loadSubagentCatalog() {
  if (!subagentCatalogPromise) {
    subagentCatalogPromise = chatApi.subagents()
      .then((payload) => (Array.isArray(payload?.items) ? payload.items : []))
      .catch((error) => {
        subagentCatalogPromise = null;
        throw error;
      });
  }
  return subagentCatalogPromise;
}

function loadFactorCatalog() {
  if (!factorCatalogPromise) {
    factorCatalogPromise = factorsApi.list()
      .then(normalizeFactorCatalog)
      .catch((error) => {
        factorCatalogPromise = null;
        throw error;
      });
  }
  return factorCatalogPromise;
}

export function buildSubagentCommandMenuItems(value, subagents, automationCopy = {}) {
  return [
    ...matchSubagentHints(value, subagents)
      .filter((item) => String(item.name).toLowerCase() !== 'auto')
      .map((item) => ({ ...item, kind: 'subagent' })),
    {
      kind: 'automation',
      name: 'auto',
      display_name: automationCopy.displayName || '',
      description: automationCopy.description || '',
    },
  ];
}

export function applySubagentCommandToSegments(segments, name) {
  return updateTrailingTextSegment(
    segments,
    (value) => getSubagentHintFragment(value) !== null,
    (value) => applySubagentHint(value, name),
  );
}

export default function useChatComposerMenus({
  segments,
  onSegmentsChange,
  disabled = false,
  availableSubagents: availableSubagentsProp,
  factorCatalog: factorCatalogProp,
  onFocusRequest,
}) {
  const { t } = useTranslation();
  const [loadedSubagents, setLoadedSubagents] = useState([]);
  const [loadedFactors, setLoadedFactors] = useState(FALLBACK_FACTOR_CATALOG);
  const [factorPickerOpen, setFactorPickerOpen] = useState(false);
  const [focusNonce, setFocusNonce] = useState(0);
  const [dismissedCommandDraft, setDismissedCommandDraft] = useState(null);
  const [activeCommandIndex, setActiveCommandIndex] = useState(0);
  const [dismissedFactorDraft, setDismissedFactorDraft] = useState(null);
  const [activeFactorIndex, setActiveFactorIndex] = useState(0);
  const rootRef = useRef(null);
  const inputRef = useRef(null);
  const commandMenuRef = useRef(null);
  const factorMenuRef = useRef(null);

  const requestInputFocus = useCallback(() => {
    setFocusNonce((current) => current + 1);
    onFocusRequest?.('last');
  }, [onFocusRequest]);

  const availableSubagents = availableSubagentsProp ?? loadedSubagents;
  const factorCatalog = factorCatalogProp ?? loadedFactors;
  const draft = composerSegmentsToText(segments);
  const subagentHintFragment = getSubagentHintFragment(draft);
  const factorHintFragment = getFactorHintFragment(draft);
  const commandMenuItems = buildSubagentCommandMenuItems(draft, availableSubagents, {
    displayName: t('chat.createAutomationCommand'),
    description: t('chat.createAutomationCommandDescription'),
  });
  const factorHints = matchFactorHints(draft, factorCatalog);
  const commandMenuOpen = !disabled
    && subagentHintFragment !== null
    && factorHintFragment === null
    && !factorPickerOpen
    && dismissedCommandDraft !== draft;
  const factorMenuOpen = !disabled
    && factorHintFragment !== null
    && subagentHintFragment === null
    && !factorPickerOpen
    && dismissedFactorDraft !== draft;
  const resolvedActiveCommandIndex = Math.min(activeCommandIndex, commandMenuItems.length - 1);
  const resolvedActiveFactorIndex = Math.min(activeFactorIndex, factorHints.length);
  const activeMenuId = factorMenuOpen
    ? FACTOR_COMMAND_MENU_ID
    : (commandMenuOpen ? SUBAGENT_COMMAND_MENU_ID : undefined);
  const activeMenuOptionId = factorMenuOpen
    ? (resolvedActiveFactorIndex === factorHints.length
      ? `${FACTOR_COMMAND_MENU_ID}-more`
      : `${FACTOR_COMMAND_MENU_ID}-option-${resolvedActiveFactorIndex}`)
    : (commandMenuOpen
      ? `${SUBAGENT_COMMAND_MENU_ID}-option-${resolvedActiveCommandIndex}`
      : undefined);

  useEffect(() => {
    if (availableSubagentsProp !== undefined) return undefined;
    let cancelled = false;
    loadSubagentCatalog()
      .then((items) => {
        if (!cancelled) setLoadedSubagents(items);
      })
      .catch(() => {
        if (!cancelled) setLoadedSubagents([]);
      });
    return () => { cancelled = true; };
  }, [availableSubagentsProp]);

  useEffect(() => {
    if (factorCatalogProp !== undefined) return undefined;
    let cancelled = false;
    loadFactorCatalog()
      .then((items) => {
        if (!cancelled) setLoadedFactors(items);
      })
      .catch(() => {
        if (!cancelled) setLoadedFactors(FALLBACK_FACTOR_CATALOG);
      });
    return () => { cancelled = true; };
  }, [factorCatalogProp]);

  useEffect(() => {
    setActiveCommandIndex(0);
  }, [draft, commandMenuItems.length]);

  useEffect(() => {
    setActiveFactorIndex(0);
  }, [draft, factorHints.length]);

  useEffect(() => {
    if (!commandMenuOpen && !factorMenuOpen) return undefined;
    const handleOutsidePointerDown = (event) => {
      if (rootRef.current?.contains(event.target)) return;
      setDismissedCommandDraft(draft);
      setDismissedFactorDraft(draft);
    };
    document.addEventListener('pointerdown', handleOutsidePointerDown, true);
    return () => document.removeEventListener('pointerdown', handleOutsidePointerDown, true);
  }, [commandMenuOpen, factorMenuOpen, draft]);

  useEffect(() => {
    if (!commandMenuOpen) return;
    commandMenuRef.current
      ?.querySelector(`[data-command-index="${resolvedActiveCommandIndex}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [commandMenuOpen, resolvedActiveCommandIndex]);

  useEffect(() => {
    if (!factorMenuOpen) return;
    factorMenuRef.current
      ?.querySelector(`[data-factor-index="${resolvedActiveFactorIndex}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [factorMenuOpen, resolvedActiveFactorIndex]);

  const selectCommandMenuItem = useCallback((item) => {
    if (!item) return;
    const nextSegments = applySubagentCommandToSegments(segments, item.name);
    onSegmentsChange(nextSegments);
    setDismissedCommandDraft(draft);
    requestInputFocus();
  }, [draft, onSegmentsChange, requestInputFocus, segments]);

  const selectFactor = useCallback((factor) => {
    if (!factor) return;
    const nextSegments = insertFactorSegment(segments, factor);
    onSegmentsChange(nextSegments);
    setDismissedFactorDraft(draft);
    setFactorPickerOpen(false);
    requestInputFocus();
  }, [draft, onSegmentsChange, requestInputFocus, segments]);

  const openFactorPicker = useCallback(() => {
    setDismissedFactorDraft(draft);
    setFactorPickerOpen(true);
  }, [draft]);

  const closeFactorPicker = useCallback(() => {
    setFactorPickerOpen(false);
    setDismissedFactorDraft(draft);
    requestInputFocus();
  }, [draft, requestInputFocus]);

  const dismissMenus = useCallback(() => {
    setDismissedCommandDraft(draft);
    setDismissedFactorDraft(draft);
  }, [draft]);

  const handleInputFocus = useCallback(() => {
    if (subagentHintFragment !== null) setDismissedCommandDraft(null);
    if (factorHintFragment !== null) setDismissedFactorDraft(null);
  }, [factorHintFragment, subagentHintFragment]);

  const handleInputKeyDown = useCallback((event) => {
    if (factorMenuOpen) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        setActiveFactorIndex((current) => (
          moveSubagentHintSelection(current, event.key, factorHints.length + 1)
        ));
        return;
      }
      if (event.key === 'Enter') {
        event.preventDefault();
        if (resolvedActiveFactorIndex === factorHints.length) openFactorPicker();
        else selectFactor(factorHints[resolvedActiveFactorIndex]);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setDismissedFactorDraft(draft);
      }
      return;
    }
    if (!commandMenuOpen) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveCommandIndex((current) => (
        moveSubagentHintSelection(current, event.key, commandMenuItems.length)
      ));
      return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      selectCommandMenuItem(commandMenuItems[resolvedActiveCommandIndex]);
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      setDismissedCommandDraft(draft);
    }
  }, [
    commandMenuItems,
    commandMenuOpen,
    draft,
    factorHints,
    factorMenuOpen,
    openFactorPicker,
    resolvedActiveCommandIndex,
    resolvedActiveFactorIndex,
    selectCommandMenuItem,
    selectFactor,
  ]);

  return {
    activeMenuId,
    activeMenuOptionId,
    commandMenuItems,
    commandMenuOpen,
    commandMenuRef,
    factorCatalog,
    factorHints,
    factorMenuOpen,
    factorMenuRef,
    factorPickerOpen,
    focusNonce,
    inputRef,
    resolvedActiveCommandIndex,
    resolvedActiveFactorIndex,
    rootRef,
    closeFactorPicker,
    dismissMenus,
    handleInputFocus,
    handleInputKeyDown,
    openFactorPicker,
    selectCommandMenuItem,
    selectFactor,
    setActiveCommandIndex,
    setActiveFactorIndex,
  };
}

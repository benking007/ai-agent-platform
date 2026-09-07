import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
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
import { shouldOpenMenuUp } from '../lib/menuPlacement.js';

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

export function applySubagentCommandToSegments(segments, name, activeSegmentId) {
  const current = Array.isArray(segments) ? segments : [];
  const updateMention = (value) => applySubagentHint(value, name);
  const activeSegmentIndex = activeSegmentId
    ? current.findIndex((segment) => (
      segment.id === activeSegmentId
      && segment.type === 'text'
      && getSubagentHintFragment(segment.value) !== null
    ))
    : -1;
  if (activeSegmentIndex >= 0) {
    return current.map((segment, index) => (
      index === activeSegmentIndex
        ? { ...segment, value: updateMention(segment.value) }
        : segment
    ));
  }
  return updateTrailingTextSegment(
    current,
    (value) => getSubagentHintFragment(value) !== null,
    updateMention,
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
  const [activeTextSegmentId, setActiveTextSegmentId] = useState(null);
  const [menuLayout, setMenuLayout] = useState({ placement: 'up', maxHeight: null });
  const [focusTarget, setFocusTarget] = useState('last');
  const rootRef = useRef(null);
  const inputRef = useRef(null);
  const commandMenuRef = useRef(null);
  const factorMenuRef = useRef(null);

  const requestInputFocus = useCallback((target = 'last') => {
    setFocusTarget(target);
    setFocusNonce((current) => current + 1);
    onFocusRequest?.(target);
  }, [onFocusRequest]);

  const availableSubagents = availableSubagentsProp ?? loadedSubagents;
  const factorCatalog = factorCatalogProp ?? loadedFactors;
  const draft = composerSegmentsToText(segments);
  const activeTextSegment = (Array.isArray(segments) ? segments : [])
    .find((segment) => segment.id === activeTextSegmentId && segment.type === 'text');
  const activeTextValue = activeTextSegment?.value ?? draft;
  const subagentHintFragment = getSubagentHintFragment(activeTextValue);
  const factorHintFragment = getFactorHintFragment(activeTextValue);
  const commandMenuItems = buildSubagentCommandMenuItems(activeTextValue, availableSubagents, {
    displayName: t('chat.createAutomationCommand'),
    description: t('chat.createAutomationCommandDescription'),
  });
  const factorHints = matchFactorHints(activeTextValue, factorCatalog);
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

  useLayoutEffect(() => {
    if (!commandMenuOpen && !factorMenuOpen) return undefined;

    const updateMenuLayout = () => {
      const triggerNode = inputRef.current || rootRef.current;
      const hostNode = rootRef.current;
      const menuNode = factorMenuOpen ? factorMenuRef.current : commandMenuRef.current;
      if (!triggerNode || !hostNode || !menuNode) return;

      const viewportHeight = window.innerHeight;
      const triggerRect = triggerNode.getBoundingClientRect();
      const hostRect = hostNode.getBoundingClientRect();
      const menuRect = menuNode.getBoundingClientRect();
      const menuCap = factorMenuOpen
        ? Math.min(480, viewportHeight * 0.58)
        : Math.min(336, viewportHeight * 0.44);
      const menuHeight = Math.min(
        Math.max(menuRect.height, menuNode.scrollHeight),
        menuCap,
      );
      const placement = shouldOpenMenuUp(triggerRect, menuHeight, viewportHeight)
        ? 'up'
        : 'down';
      const viewportMargin = 8;
      const availableHeight = placement === 'up'
        ? hostRect.top - viewportMargin
        : viewportHeight - hostRect.bottom - viewportMargin;
      const maxHeight = Math.max(0, Math.floor(availableHeight));

      setMenuLayout((current) => (
        current.placement === placement && current.maxHeight === maxHeight
          ? current
          : { placement, maxHeight }
      ));
    };

    updateMenuLayout();
    window.addEventListener('resize', updateMenuLayout);
    window.addEventListener('scroll', updateMenuLayout, true);
    return () => {
      window.removeEventListener('resize', updateMenuLayout);
      window.removeEventListener('scroll', updateMenuLayout, true);
    };
  }, [
    commandMenuItems.length,
    commandMenuOpen,
    factorHints.length,
    factorMenuOpen,
  ]);

  const selectCommandMenuItem = useCallback((item) => {
    if (!item) return;
    const nextSegments = applySubagentCommandToSegments(segments, item.name, activeTextSegmentId);
    onSegmentsChange(nextSegments);
    setDismissedCommandDraft(draft);
    requestInputFocus(activeTextSegmentId || 'last');
  }, [activeTextSegmentId, draft, onSegmentsChange, requestInputFocus, segments]);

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

  const handleInputFocus = useCallback((event) => {
    const focusedValue = event?.currentTarget?.textContent ?? '';
    setActiveTextSegmentId(event?.currentTarget?.dataset?.segmentId || null);
    if (getSubagentHintFragment(focusedValue) !== null) setDismissedCommandDraft(null);
    if (getFactorHintFragment(focusedValue) !== null) setDismissedFactorDraft(null);
  }, []);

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
    focusTarget,
    inputRef,
    menuMaxHeight: menuLayout.maxHeight,
    menuPlacement: menuLayout.placement,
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

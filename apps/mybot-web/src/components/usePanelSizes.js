import { useCallback, useEffect, useRef, useState } from 'react';
import { fitPanels, normalizeInvestmentWidth, normalizeRailWidth, readPanelPreferences, writePanelPreferences } from '../lib/panelSizing.js';

function storage() { try { return window.localStorage; } catch { return undefined; } }

export default function usePanelSizes(rightOpen) {
  const [preferences, setPreferences] = useState(() => readPanelPreferences(storage()));
  const preferencesRef = useRef(preferences);
  preferencesRef.current = preferences;
  const [viewport, setViewport] = useState(() => window.innerWidth);
  useEffect(() => {
    const update = () => setViewport(window.innerWidth);
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);
  const update = useCallback((side, width, persist = false) => {
    const next = { ...preferencesRef.current, [side]: side === 'left' ? normalizeRailWidth(width) : normalizeInvestmentWidth(width) };
    preferencesRef.current = next;
    setPreferences(next);
    if (persist) writePanelPreferences(storage(), next);
  }, []);
  return { ...fitPanels(preferences, viewport, rightOpen), update };
}

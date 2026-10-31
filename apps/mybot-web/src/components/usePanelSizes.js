import { useCallback, useEffect, useRef, useState } from 'react';
import { fitPanels, normalizeInvestmentWidth, normalizeRailWidth, readPanelPreferences, writePanelPreferences } from '../lib/panelSizing.js';

function storage() { try { return window.localStorage; } catch { return undefined; } }

export default function usePanelSizes(rightOpen) {
  const [preferences, setPreferences] = useState(() => readPanelPreferences(storage()));
  const [preview, setPreview] = useState(null);
  const [viewport, setViewport] = useState(() => window.innerWidth);
  useEffect(() => {
    const update = () => setViewport(window.innerWidth);
    window.addEventListener('resize', update);
    return () => window.removeEventListener('resize', update);
  }, []);
  const layout = fitPanels(preview?.preferences || preferences, viewport, rightOpen, preview?.side);
  const layoutRef = useRef(layout);
  layoutRef.current = layout;
  const update = useCallback((side, width, persist = false, phase) => {
    if (phase === 'cancel') { setPreview(null); return; }
    const current = layoutRef.current;
    const next = { left: current.left, right: current.right, [side]: width };
    if (!persist) { setPreview({ side, preferences: next }); return; }
    const settled = { left: normalizeRailWidth(next.left), right: normalizeInvestmentWidth(next.right) };
    setPreferences(settled);
    setPreview(null);
    writePanelPreferences(storage(), settled);
  }, []);
  return { ...layout, update };
}

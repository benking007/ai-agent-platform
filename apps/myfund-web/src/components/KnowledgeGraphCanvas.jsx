import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { GraphChart } from 'echarts/charts';
import { TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import {
  buildKnowledgeGraphOption,
  buildKnowledgeGraphSelectionPatch,
  buildKnowledgeGraphVisualOption,
  KNOWLEDGE_GRAPH_SERIES_ID,
  readKnowledgeGraphPalette,
} from '../lib/knowledgeGraph.js';
import { useTranslation } from '../lib/i18n.js';

echarts.use([GraphChart, TooltipComponent, CanvasRenderer]);

function preserveCurrentPositions(chart) {
  const series = chart.getModel()?.getSeriesByIndex(0);
  if (!series || series.id !== KNOWLEDGE_GRAPH_SERIES_ID) return;
  const data = series.getData();
  const points = { ...(series.preservedPoints || {}) };
  data.each((dataIndex) => {
    const point = data.getItemLayout(dataIndex);
    if (point && Number.isFinite(point[0]) && Number.isFinite(point[1])) {
      points[data.getId(dataIndex)] = point.slice();
    }
  });
  // ECharts graphForceLayout reads this id-keyed cache before creating a new
  // force instance. Syncing it also preserves positions changed by dragging.
  series.preservedPoints = points;
}

export default function KnowledgeGraphCanvas({
  nodes,
  links,
  selectedId,
  onSelectNode,
}) {
  const { t, theme } = useTranslation();
  const containerRef = useRef(null);
  const chartRef = useRef(null);
  const onSelectRef = useRef(onSelectNode);
  const selectedRef = useRef(selectedId);
  const visualContextRef = useRef(null);
  const syncedSelectionRef = useRef(undefined);
  onSelectRef.current = onSelectNode;
  selectedRef.current = selectedId;

  const readPalette = () => readKnowledgeGraphPalette(
    getComputedStyle(document.documentElement),
  );

  const syncSelection = (chart, { force = false, palette } = {}) => {
    const selectionKey = selectedRef.current == null
      ? null
      : String(selectedRef.current);
    if (!force && syncedSelectionRef.current === selectionKey) return;
    const selectionPalette = palette || readPalette();
    preserveCurrentPositions(chart);
    chart.setOption(buildKnowledgeGraphSelectionPatch({
      nodes,
      links,
      selectedId: selectedRef.current,
      palette: selectionPalette,
    }), { notMerge: false, lazyUpdate: false });
    syncedSelectionRef.current = selectionKey;
  };

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return undefined;

    const chart = echarts.init(container);
    chartRef.current = chart;

    chart.on('click', (params) => {
      if (params.dataType !== 'node') return;
      const id = String(params.data?.id ?? '');
      const isSelected = selectedRef.current != null
        && String(selectedRef.current) === id;
      onSelectRef.current?.(isSelected ? null : (params.data?.__raw || params.data));
    });

    const zr = chart.getZr();
    let pointerDown = { x: 0, y: 0 };
    zr.on('mousedown', (event) => {
      pointerDown = { x: event.offsetX, y: event.offsetY };
    });
    zr.on('click', (event) => {
      const moved = Math.hypot(
        event.offsetX - pointerDown.x,
        event.offsetY - pointerDown.y,
      );
      if (!event.target && moved < 6) onSelectRef.current?.(null);
    });

    let resizeTimer;
    const resize = () => {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        preserveCurrentPositions(chart);
        chart.resize();
      }, 80);
    };
    let observer;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(resize);
      observer.observe(container);
    } else {
      window.addEventListener('resize', resize);
    }

    return () => {
      window.clearTimeout(resizeTimer);
      observer?.disconnect();
      window.removeEventListener('resize', resize);
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const palette = readPalette();
    preserveCurrentPositions(chart);
    chart.setOption(buildKnowledgeGraphOption({
      nodes,
      links,
      palette,
      t,
    }), { notMerge: false, lazyUpdate: false });
    chart.setOption(buildKnowledgeGraphVisualOption({ nodes, palette, t }), {
      notMerge: false,
      lazyUpdate: false,
    });
    visualContextRef.current = { t, theme };
    syncSelection(chart, { force: true, palette });
  }, [links, nodes]);

  useEffect(() => {
    const chart = chartRef.current;
    const previous = visualContextRef.current;
    if (!chart || !previous || (previous.t === t && previous.theme === theme)) return;
    const palette = readPalette();
    preserveCurrentPositions(chart);
    chart.setOption(buildKnowledgeGraphVisualOption({ nodes, palette, t }), {
      notMerge: false,
      lazyUpdate: false,
    });
    visualContextRef.current = { t, theme };
    syncSelection(chart, { force: true, palette });
  }, [t, theme]);

  useEffect(() => {
    const chart = chartRef.current;
    if (chart) syncSelection(chart);
  }, [nodes, selectedId]);

  return (
    <div
      ref={containerRef}
      className="kg-canvas"
      role="img"
      aria-label={t('knowledgeGraph.canvasLabel')}
    />
  );
}

import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { GraphChart } from 'echarts/charts';
import { TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import {
  buildKnowledgeGraphOption,
  readKnowledgeGraphPalette,
} from '../lib/knowledgeGraph.js';
import { useTranslation } from '../lib/i18n.js';

echarts.use([GraphChart, TooltipComponent, CanvasRenderer]);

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
  onSelectRef.current = onSelectNode;
  selectedRef.current = selectedId;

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
      resizeTimer = window.setTimeout(() => chart.resize(), 80);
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
    const palette = readKnowledgeGraphPalette(
      getComputedStyle(document.documentElement),
    );
    chart.setOption(buildKnowledgeGraphOption({
      nodes,
      links,
      palette,
      selectedId,
      t,
    }), { notMerge: true, lazyUpdate: true });
  }, [links, nodes, selectedId, t, theme]);

  return (
    <div
      ref={containerRef}
      className="kg-canvas"
      role="img"
      aria-label={t('knowledgeGraph.canvasLabel')}
    />
  );
}

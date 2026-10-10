import { useLayoutEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import NewTask from '../pages/NewTask.jsx';
import Watchlist from '../pages/Watchlist.jsx';
import Automations from '../pages/Automations.jsx';
import SkillPubs from '../pages/SkillPubs.jsx';
import Artifacts from '../pages/Artifacts.jsx';
import Settings from '../pages/Settings.jsx';

// Imported only by the DEV-only DesktopQA route. Requests remain blocked by
// myfundLocalQA; these are actual page components, not copies of their layouts.
const pages = [
  ['home', '新任务', NewTask], ['watchlist', '我的持仓', Watchlist],
  ['automations', '自动化', Automations], ['skills', 'SkillHubs', SkillPubs],
  ['artifacts', '产物', Artifacts], ['settings', '设置', Settings],
  ['history', '历史会话', NewTask],
  ['fresh', '预分配新任务', NewTask],
];

export default function DesktopLayoutQA({ onBack }) {
  const [searchParams, setSearchParams] = useSearchParams();
  // Page and session must change in one router update. Updating independent
  // state first would itself create a misleading one-frame layout switch.
  const requestedPage = searchParams.get('qaPage') || (searchParams.has('session') ? 'history' : 'home');
  const page = pages.some(([key]) => key === requestedPage) ? requestedPage : 'home';
  const [metrics, setMetrics] = useState(null);
  const Page = pages.find(([key]) => key === page)[2];
  useLayoutEffect(() => {
    const main = document.querySelector('.app-main');
    const content = main?.querySelector('.page-wrap, .template-grid, .chat-messages-content');
    if (!main || !content) return undefined;
    let firstWidth;
    let firstX;
    let maxDelta = 0;
    let maxXDelta = 0;
    let viewportWidth = window.innerWidth;
    const measure = () => {
      if (!content.isConnected) return;
      const { x, width } = content.getBoundingClientRect();
      if (viewportWidth !== window.innerWidth) {
        viewportWidth = window.innerWidth;
        firstWidth = width;
        firstX = x;
        maxDelta = 0;
        maxXDelta = 0;
      }
      firstWidth ??= width;
      firstX ??= x;
      maxDelta = Math.max(maxDelta, Math.abs(width - firstWidth));
      maxXDelta = Math.max(maxXDelta, Math.abs(x - firstX));
      setMetrics({ x, width, delta: width - firstWidth, maxDelta, maxXDelta, mainWidth: main.clientWidth });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(main);
    observer.observe(content);
    return () => observer.disconnect();
  }, [page, searchParams.toString()]);
  return <>
    <Page key={page} />
    <aside aria-label="页面宽度验收" style={{ position: 'fixed', bottom: 4, left: 8, right: 8, zIndex: 100, display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', padding: 8, background: 'var(--card-bg)', border: '1px solid var(--border)', fontSize: 11 }}>
      <span>本地组件验收 · 接口禁用</span>
      {pages.map(([key, label]) => <button type="button" aria-pressed={page === key} key={key} onClick={() => {
        const params = key === 'history' ? { qaPage: key, session: '999999991' }
          : key === 'fresh' ? { qaPage: key, session: '550e8400-e29b-41d4-a716-446655440000', new: '1' }
            : { qaPage: key };
        setSearchParams(params, { replace: true });
      }}>{label}</button>)}
      <button type="button" onClick={() => { setSearchParams({}, { replace: true }); onBack(); }}>返回验收</button>
      <output data-testid="layout-metrics">{metrics ? JSON.stringify(metrics) : '测量中'}</output>
    </aside>
  </>;
}

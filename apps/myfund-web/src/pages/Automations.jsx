import Topbar from '../components/Topbar.jsx';
import Sidebar from '../components/Sidebar.jsx';

// 参照视觉规范首页 W1–W6 模板卡风格（第一期仅展示，点击提示后续版本）
const TEMPLATES = [
  { title: 'W1 盯到某个时点', desc: '在指定时间点提醒，例如收盘、财报发布后…' },
  { title: 'W2 按我的理由盯', desc: '用一句话描述你的逻辑，myfund 帮你盯…' },
  { title: 'W3 条件触发提醒', desc: '跌破均线、RSI 超卖、量能异动等条件触发…' },
  { title: 'W4 组合定期体检', desc: '定期检查自选组合的健康度与风险暴露…' },
  { title: 'W5 产业链盯梢', desc: '沿产业链上下游跟踪消息与价格传导…' },
  { title: 'W6 我的定时研报', desc: '定时生成自选股的解读研报…' },
];

export default function Automations() {
  const handleNewTask = () => {
    // 第一期占位：指向后续版本
    window.alert('「新建任务」将在后续版本开放，敬请期待。');
  };

  return (
    <div className="app-shell">
      <Topbar />
      <div className="app-body">
        <Sidebar />
        <main className="app-main">
          <div className="dashboard-header">
            <div>
              <h1 className="page-title">自动化</h1>
              <p className="page-sub">无人值守的自动盯盘任务，独立执行、不等待审批</p>
            </div>
            <button className="btn-primary" onClick={handleNewTask}>
              + 新建任务
            </button>
          </div>

          <div className="list-card" style={{ marginBottom: 20 }}>
            <div className="empty-state">
              <div className="empty-title">还没有自动化任务</div>
              <div>
                点击右上角「新建任务」，从监控模板开始创建你的第一个自动盯盘任务（后续版本开放）。
              </div>
            </div>
          </div>

          <h2 style={{ fontSize: 16, margin: '0 0 12px', color: 'var(--text-sub)' }}>监控模板（预览）</h2>
          <div className="automation-grid">
            {TEMPLATES.map((t) => (
              <div
                key={t.title}
                className="automation-card"
                role="button"
                tabIndex={0}
                onClick={handleNewTask}
                onKeyDown={(e) => e.key === 'Enter' && handleNewTask()}
              >
                <div className="automation-card-title">{t.title}</div>
                <p className="automation-card-desc">{t.desc}</p>
              </div>
            ))}
          </div>
        </main>
      </div>
    </div>
  );
}

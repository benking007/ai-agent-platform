import { useMemo, useRef, useState } from 'react';
import ChatStream from '../components/ChatStream.jsx';
import CommandBar from '../components/CommandBar.jsx';
import LogoMark from '../components/LogoMark.jsx';
import DesktopDownload from '../components/DesktopDownload.jsx';
import { WorkflowDesigner } from '../components/WorkflowDesigner.jsx';
import { createNode } from '../lib/workflowGraph.js';
import { PromptPreview } from '../components/CommandBar.jsx';
import RechargeCheckoutModal from '../components/RechargeCheckoutModal.jsx';
import { translate } from '../lib/i18n.js';
import '../styles/account.css';
import { AccountNav, ProfileSection } from '../pages/Account.jsx';
import { StoreLink } from '../pages/SkillPubs.jsx';
import DesktopGoogleLogin from '../components/DesktopGoogleLogin.jsx';
import AuthCard from '../components/AuthCard.jsx';
import NewTask from '../pages/NewTask.jsx';
import DesktopLayoutQA from './DesktopLayoutQA.jsx';

const paragraph = '这是一段仅供界面验收的示例内容，用来检查中文字号、行距与跨段选中。并非行情或投资建议。';
const table = `| 往下压的 | 往上托的 |\n| --- | --- |\n| 港股 10 月 2 日跌超 2%，年内第二次跌破 24000 | 9·29 政策组合拳（房贷贴息 + PSL 降息 25bp + 再贷款） |\n| 美债 10 年期 5.28%、30 年期 5.62%，24 年新高 | 9 月制造业 PMI 回到 50.1，重上扩张区 |\n| 布伦特原油破 100 美元，输入型通胀 | 三季报近七成预喜，134 家节后集中披露 |`;
const messages = [
  { role: 'user', content: '第一轮：分析示例中的风险与支撑因素\n' + paragraph.repeat(10) },
  { role: 'assistant', content: '## 第一轮界面样本\n\n' + table + '\n\n' + Array(12).fill(paragraph).join('\n\n') },
  { role: 'user', content: '第二轮：看现在的局势，可以买入吗？（本地界面样本）' },
  { role: 'assistant', content: '## 第二轮界面样本\n\n' + Array(12).fill(paragraph).join('\n\n') },
];
function sampleGraph() {
  const nodes = ['product', 'indicator', 'trigger', 'prompt', 'output'].map((type, i) => ({ ...createNode(type, { x: i * 260, y: i % 2 ? -220 : 100 }), id: 'qa-' + type }));
  nodes[0].data.symbol = '600519.SH';
  nodes[1].data = { field: 'boll_pos', op: 'eq', value: 'lower' };
  nodes[3].data.text = '这是未保存的本地演示，不执行、不通知。';
  return { nodes, edges: nodes.slice(1).map((node, i) => ({ id: 'qa-edge-' + i, source: nodes[i].id, target: node.id })) };
}

export default function DesktopQA() {
  const [tab, setTab] = useState('chat');
  const [collapsed, setCollapsed] = useState(false);
  const [graph, setGraph] = useState(sampleGraph);
  const [draft, setDraft] = useState('');
  const [notice, setNotice] = useState('');
  const [recharge, setRecharge] = useState(false);
  const [checkoutFailure, setCheckoutFailure] = useState(false);
  const [storeFailure, setStoreFailure] = useState(false);
  const [googleFailure, setGoogleFailure] = useState(false);
  const googlePending = useRef(null);
  const googleFixture = useMemo(() => ({
    loginGoogle: () => new Promise((resolve, reject) => { googlePending.current = { resolve, reject }; }),
    cancelGoogleLogin: async () => { googlePending.current?.reject(new Error('Google 登录已取消（本地样本）')); googlePending.current = null; },
    reopenGoogleLogin: async () => { setNotice('本地模拟：重新打开系统浏览器；没有实际 Google 请求'); },
  }), []);
  const simulateStore = async () => {
    await new Promise(resolve => setTimeout(resolve, 800));
    if (storeFailure) throw new Error('Offline fixture');
    setNotice('本地模拟：已请求打开内置 Skill 商店（没有访问商店，没有购买）');
    return { opened: true };
  };
  const [accountSection, setAccountSection] = useState('account');
  const [accountProfile, setAccountProfile] = useState({ username: 'qa-only', display_name: '布局测试用户', email: 'qa@example.invalid', avatar_type: 'text', avatar_text: 'QA', avatar_color: '#B42318', preferences: { theme: 'light', language: 'zh' } });
  const [timezone, setTimezone] = useState('Asia/Shanghai');
  const [qaLanguage, setQaLanguage] = useState('zh');
  const accountT = (key, values) => translate(key, values, qaLanguage);
  const noSave = event => { event?.preventDefault?.(); setNotice('本地样本：没有提交账户修改'); };
  const simulateCheckout = async ({ money }) => {
    await new Promise(resolve => setTimeout(resolve, 800));
    if (checkoutFailure) throw new Error('Offline fixture');
    setNotice(`本地模拟：已请求打开 ${money} 元的独立充值浏览器（没有网络请求，没有付款）`);
    return { opened: true };
  };
  if (tab === 'layout') return <DesktopLayoutQA onBack={() => setTab('home')} />;
  if (tab === 'download') return <>
    <NewTask />
    <div style={{ position: 'fixed', bottom: 8, left: 8, zIndex: 100, background: 'var(--card-bg)', padding: 8, border: '1px solid var(--border)', fontSize: 11 }}>
      本地样本 · 未连接业务接口 <button type="button" onClick={() => setTab('home')}>返回验收</button>
    </div>
  </>;
  if (tab === 'account') return <div className="account-page">
    <AccountNav section={accountSection} onSectionChange={setAccountSection} profile={accountProfile} language={qaLanguage} onLanguageChange={setQaLanguage} t={accountT} />
    <main className="account-main" tabIndex={0} aria-label="账户内容滚动区">
      <p>开发专用样本：复用真实账户导航与表单，不读取账户，不保存修改。</p>
      <button className="btn-secondary" onClick={() => setTab('home')}>返回本地验收</button>
      <ProfileSection profile={accountProfile} setProfile={setAccountProfile} onSave={noSave} onUpload={() => noSave()} notice={notice} timezoneChoice={timezone} setTimezoneChoice={setTimezone} customTimezone={timezone} setCustomTimezone={setTimezone} onSaveTimezone={noSave} t={accountT} />
      <p data-testid="account-content-end">账户内容底部 · 滚动验收终点</p>
    </main>
  </div>;
  return <div className={`app-shell desktop-qa${collapsed ? ' is-sidebar-collapsed' : ''}`}>
    <aside className="sidebar" style={{ width: collapsed ? 64 : 240 }}>
      <div className="sidebar-brand"><span className="sidebar-logo"><LogoMark />{!collapsed && <>myfund<sup className="logo-domain">.work</sup></>}</span></div>
      <button className="btn-secondary" onClick={() => setCollapsed(value => !value)} aria-label="展开或收起侧栏">{collapsed ? '›' : '收起'}</button>
      <nav className="sidebar-nav" style={{ marginTop: 20 }}>
        {[['home', '新任务'], ['layout', '页面宽度验收'], ['download', '下载布局验收'], ['chat', '对话与表格'], ['canvas', '自动化画布'], ['scrollbars', '滚动条验收'], ['checkout', '充值交互验收'], ['account', '账户布局验收'], ['store', 'Skill 商店验收'], ['google', 'Google 登录验收']].map(([key, label]) => <button className={`sidebar-item${tab === key ? ' active' : ''}`} key={key} onClick={() => setTab(key)}>{collapsed ? label.slice(0, 1) : label}</button>)}
      </nav>
      <span className="text-muted" style={{ fontSize: 11 }}>本地 QA</span>
    </aside>
    <main className={`app-main${tab === 'chat' ? ' app-main-chat' : ''}`}>
      {tab === 'home' && <DesktopDownload />}
      <div style={{ padding: '8px 24px', fontSize: 12, background: 'var(--gold-bg)', flexShrink: 0 }}>开发专用界面样本：不登录、不保存自动化、不运行任务、不产生费用。</div>
      {tab === 'chat' && <ChatStream messages={messages} onSend={() => setNotice('未发送：这是本地界面样本')} />}
      {tab === 'google' && <>
        <AuthCard title="登录" subtitle="本地交互样本 · 不授权、不读取账户">
          <DesktopGoogleLogin desktopAuth={googleFixture} onBusy={busy => { if (busy) setNotice(''); }} onSuccess={() => { googlePending.current = null; setNotice('本地模拟：客户端已接到成功结果，没有保存登录状态'); }} />
          <p className="account-help-text">点击 Google 后，可用下方按钮模拟浏览器返回结果；也可测试取消与重新打开。</p>
          <label><input type="checkbox" checked={googleFailure} onChange={event => setGoogleFailure(event.target.checked)} /> 模拟授权失败</label>
          <p><button className="btn-secondary" onClick={() => {
            if (googleFailure) googlePending.current?.reject(new Error('Google 授权失败，请重试（本地样本）'));
            else googlePending.current?.resolve({ token: 'desktop-session', username: 'qa-only' });
          }}>模拟浏览器完成</button></p>
        </AuthCard>
      </>}
      {tab === 'store' && <section className="page-wrap skillpubs-page">
        <h1>Skill 商店验收</h1>
        <p>复用真实商店入口，模拟桌面桥接；不访问商店、不登录、不购买。</p>
        <label><input type="checkbox" checked={storeFailure} onChange={event => { setStoreFailure(event.target.checked); setNotice(''); }} /> 模拟商店打开失败</label>
        <div className="skillpubs-intro-actions"><StoreLink desktopStore={simulateStore} /></div>
      </section>}
      {tab === 'checkout' && <section className="page-wrap">
        <h1>充值交互验收</h1>
        <p>此处只模拟桌面桥接成功 / 失败，不打开商户页面，不创建订单，不付款。</p>
        <label><input type="checkbox" checked={checkoutFailure} onChange={event => setCheckoutFailure(event.target.checked)} /> 模拟浏览器打开失败</label>
        <p><button className="btn-primary" onClick={() => { setNotice(''); setRecharge(true); }}>打开充值弹窗</button></p>
        {recharge && <RechargeCheckoutModal username="qa-only" t={(key, values) => translate(key, values, 'zh')} desktopCheckout={simulateCheckout} onClose={() => setRecharge(false)} />}
      </section>}
      {tab === 'canvas' && <div style={{ height: 'calc(100% - 38px)' }}>
        <output aria-label="画布连线数量" style={{ display: 'block', fontSize: 12, marginBlock: 8 }}>连线：{graph.edges.length}</output>
        <WorkflowDesigner value={graph} onChange={setGraph} />
      </div>}
      {tab === 'scrollbars' && <section className="page-wrap">
        <h1>滚动条验收</h1>
        <p>侧栏、内容与横向表格使用同一透明槽样式。悬停或键盘聚焦后显示滑块，滚轮与方向键仍可用。</p>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 32, marginTop: 24 }}>
          <nav aria-label="长侧栏滚动样本" tabIndex={0} className="sidebar-nav" style={{ flex: '0 0 240px', height: 320, background: 'var(--sidebar)', padding: 16 }}>
            {Array.from({ length: 30 }, (_, i) => <div className="sidebar-item" key={i}>历史对话样本 {i + 1}</div>)}
          </nav>
          <div aria-label="内容滚动样本" tabIndex={0} style={{ flex: '1 1 280px', minWidth: 0, height: 320, overflow: 'auto', padding: 16, background: 'var(--card-bg)' }}>
            {Array.from({ length: 30 }, (_, i) => <p key={i}>{i + 1} · {paragraph}</p>)}
          </div>
        </div>
        <div aria-label="横向滚动样本" tabIndex={0} style={{ overflow: 'auto', marginTop: 32, padding: 16, background: 'var(--card-bg)' }}>
          <p style={{ width: 1800 }}>{paragraph.repeat(6)}</p>
        </div>
      </section>}
      {tab === 'home' && <div className="page-wrap">
        <div className="home-hero"><h1 className="hero-title">你想让我们研究什么？</h1><CommandBar value={draft} onChange={setDraft} onSubmit={() => setNotice('未发送：这是本地界面样本')} /></div>
        <div className="template-grid" style={{ marginTop: 32 }}>
          {['个股三好学生', '均线躺平盯盘', '基金盘前解读'].map(title => <button className="template-card" key={title} onClick={() => setDraft(title)}><h2 className="template-title">{title}</h2><PromptPreview parts={[{ type: 'text', value: '请分析所关注产品的数据，核对口径，并整理重点与风险。这是用于检查排版与留白的本地示例。' }]} /></button>)}
        </div>
      </div>}
      {notice && <p role="status">{notice}</p>}
    </main>
  </div>;
}

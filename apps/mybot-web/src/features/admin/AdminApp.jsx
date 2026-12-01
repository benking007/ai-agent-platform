import { useEffect, useState } from 'react';
import { Link, Navigate, useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import BotRail from '../../components/BotRail.jsx';
import { usePreferences } from '../../components/PreferencesProvider.jsx';
import { accountApi } from '../../lib/accountApi.js';
import { ADMIN_SECTIONS, adminSection, adminText } from '../../lib/adminPayload.js';
import AccountPanel from './AccountPanel.jsx';
import BotsPanel from './BotsPanel.jsx';
import CopyPanel from './CopyPanel.jsx';
import DataPanel from './DataPanel.jsx';
import MicroPanel from './MicroPanel.jsx';
import ModelsPanel from './ModelsPanel.jsx';
import OpsPanel from './OpsPanel.jsx';
import RuntimePanel from './RuntimePanel.jsx';
import './admin.css';

const PANELS = {
  account: AccountPanel,
  models: ModelsPanel,
  runtime: RuntimePanel,
  copy: CopyPanel,
  ops: OpsPanel,
  micro: MicroPanel,
  bots: BotsPanel,
  data: DataPanel,
};

export default function AdminApp() {
  const { section } = useParams();
  const navigate = useNavigate();
  const { language } = usePreferences();
  const text = (zh, en) => adminText(language, zh, en);
  const [bots, setBots] = useState([]);
  const [phase, setPhase] = useState('loading');
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width: 760px)').matches);
  const [open, setOpen] = useState(false);
  const current = adminSection(section);

  useEffect(() => {
    let live = true;
    accountApi.profile().then(async (profile) => {
      if (!live) return;
      if (profile?.role !== 'admin') {
        setPhase('forbidden');
        return;
      }
      const data = await mybotsApi.list();
      if (!live) return;
      setBots(data?.bots || []);
      setPhase('ready');
    }).catch((error) => {
      if (live) setPhase(error?.status === 401 ? 'forbidden' : 'error');
    });
    return () => { live = false; };
  }, []);

  useEffect(() => {
    const media = window.matchMedia('(max-width: 760px)');
    const apply = () => setCompact(media.matches);
    media.addEventListener('change', apply);
    return () => media.removeEventListener('change', apply);
  }, []);

  if (!section) return <Navigate to="/admin/account" replace />;
  if (section && !current) return <Navigate to="/admin/account" replace />;
  if (phase === 'forbidden') {
    return (
      <main className="admin-boot">
        <h1>{text('需要管理员权限', 'Administrator access required')}</h1>
        <Link to="/">{text('返回对话', 'Back to chat')}</Link>
      </main>
    );
  }
  if (phase === 'error') {
    return <main className="admin-boot"><p role="alert">{text('管理页暂时打不开', 'The admin page could not be opened')}</p></main>;
  }
  if (phase === 'loading') return <main className="admin-boot" aria-busy="true">{text('正在打开管理页', 'Opening admin')}</main>;

  const Panel = PANELS[current];
  return (
    <div className="app-shell chat-shell admin-shell" data-testid="admin-shell">
      <div className="chat-body">
        <BotRail
          bots={bots}
          activeId=""
          open={open}
          compact={compact}
          onClose={() => setOpen(false)}
          onLogout={() => { setToken(''); navigate('/login', { replace: true }); }}
          onBotCreated={(bot) => setBots((list) => [...list, bot])}
        />
        <main className="admin-main">
          <header className="admin-head">
            {compact ? <button type="button" className="admin-menu" onClick={() => setOpen(true)}>{text('菜单', 'Menu')}</button> : null}
            <div>
              <h1>{text('InvstBot 管理', 'InvstBot admin')}</h1>
              <p>{text('一个入口管理整个系统。', 'One entry for the whole system.')}</p>
            </div>
          </header>
          <nav className="admin-nav" aria-label={text('管理分区', 'Admin sections')} data-testid="admin-nav">
            {ADMIN_SECTIONS.map((item) => (
              <Link key={item.id} to={`/admin/${item.id}`} aria-current={item.id === current ? 'page' : undefined}>{adminText(language, item.zh, item.en)}</Link>
            ))}
          </nav>
          <Panel language={language} />
        </main>
      </div>
    </div>
  );
}

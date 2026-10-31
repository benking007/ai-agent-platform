import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { mybotsApi, setToken } from '../api.js';
import { useBotActivity } from '../components/BotActivityProvider.jsx';
import BotRail from '../components/BotRail.jsx';
import usePanelSizes from '../components/usePanelSizes.js';

export default function Connectors() {
  const navigate = useNavigate();
  const { markFocused } = useBotActivity();
  const [bots, setBots] = useState([]);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const panels = usePanelSizes(false);

  useEffect(() => {
    markFocused(null);
  }, [markFocused]);

  useEffect(() => {
    mybotsApi.list()
      .then((data) => setBots(data.bots || []))
      .catch(() => {});
  }, []);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  return (
    <div className="app-shell chat-shell" style={{ '--rail-w': `${panels.left}px` }}>
      <div className="chat-body">
        <BotRail
          bots={bots}
          width={panels.left}
          maxWidth={panels.leftMax}
          compact={panels.compact}
          onResize={(width, persist, phase) => panels.update('left', width, persist, phase)}
          marketInitial
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          onMarketClose={() => navigate('/', { replace: true })}
          onLogout={logout}
        />
        <div className="chat-main" />
      </div>
    </div>
  );
}

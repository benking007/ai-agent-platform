import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import ManageScaffold from './ManageScaffold.jsx';

export default function ManagePlaceholder({ title }) {
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [drawerOpen, setDrawerOpen] = useState(false);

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
    <ManageScaffold
      botId={botId}
      bots={bots}
      title={title}
      backTo={`/${botId}/manage`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <div className="manage-placeholder">
        <p>即将推出</p>
        <p className="manage-muted">此功能将在后续版本开放。</p>
      </div>
    </ManageScaffold>
  );
}

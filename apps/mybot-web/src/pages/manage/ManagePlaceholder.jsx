import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

export default function ManagePlaceholder({ title }) {
  const { t } = useTranslation();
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
        <p>{t('manage.comingSoon')}</p>
        <p className="manage-muted">{t('manage.comingSoonBody')}</p>
      </div>
    </ManageScaffold>
  );
}

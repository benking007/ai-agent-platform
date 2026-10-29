import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import PeerThread from '../../components/PeerThread.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { Reader } from '../Chat.jsx';
import ManageScaffold from './ManageScaffold.jsx';

function StatusIcon({ uiStatus }) {
  if (uiStatus === 'in_progress') {
    return <span className="expert-list-spin" aria-hidden="true" />;
  }
  if (uiStatus === 'completed') {
    return (
      <span className="expert-list-icon done" aria-hidden="true">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M4 19V5M4 19h16M8 15v-4M12 15V9M16 15V7" />
        </svg>
      </span>
    );
  }
  return <span className="expert-list-icon" aria-hidden="true" />;
}

export default function ExpertAnalysis() {
  const { t } = useTranslation();
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState(null);
  const [readerView, setReaderView] = useState(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [narrowViewport, setNarrowViewport] = useState(() => (
    typeof window !== 'undefined' ? window.matchMedia('(max-width: 720px)').matches : false
  ));

  const bot = bots.find((item) => String(item.id) === String(botId));

  useEffect(() => {
    const media = window.matchMedia('(max-width: 720px)');
    const sync = () => setNarrowViewport(media.matches);
    sync();
    media.addEventListener('change', sync);
    return () => media.removeEventListener('change', sync);
  }, []);

  const loadList = useCallback(() => {
    setLoading(true);
    return mybotsApi.expertCalls(botId, { limit: 50 })
      .then((data) => {
        setItems(Array.isArray(data?.items) ? data.items : []);
        setError('');
      })
      .catch((err) => {
        setError(err.message || t('chat.loadFailed'));
      })
      .finally(() => setLoading(false));
  }, [botId, t]);

  useEffect(() => {
    let cancelled = false;
    mybotsApi.list()
      .then((data) => {
        if (!cancelled) setBots(data.bots || []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    loadList();
    const timer = setInterval(() => {
      loadList().catch(() => {});
    }, 5000);
    return () => clearInterval(timer);
  }, [loadList]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  const showThread = Boolean(selected);
  const mobileThread = showThread && narrowViewport;

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title={t('manage.expert')}
      backTo={mobileThread ? undefined : `/${botId}/manage`}
      onBack={mobileThread ? () => setSelected(null) : undefined}
      narrow={!showThread || narrowViewport}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <div className={`expert-layout${showThread ? ' has-thread' : ''}`}>
        {!(showThread && mobileThread) ? (
          <div className="expert-list-pane">
            {loading && !items.length ? <p className="manage-muted">{t('manage.loading')}</p> : null}
            {error ? <p className="error">{error}</p> : null}
            {!loading && !items.length && !error ? (
              <p className="manage-muted">{t('expert.empty')}</p>
            ) : null}
            <ul className="expert-list">
              {items.map((item) => {
                const active = selected?.call_id === item.call_id;
                return (
                  <li key={item.call_id}>
                    <button
                      type="button"
                      className={`expert-list-item${active ? ' active' : ''}`}
                      onClick={() => setSelected({
                        call_id: item.call_id,
                        status: item.status,
                      })}
                    >
                      <StatusIcon uiStatus={item.ui_status} />
                      <span className="expert-list-copy">
                        <span className="expert-list-title">{item.title}</span>
                        <span className="expert-list-status">{item.status_label}</span>
                      </span>
                      <span className="manage-row-chevron" aria-hidden="true">›</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}
        {showThread ? (
          <div className="expert-thread-pane">
            {mobileThread ? (
              <button
                type="button"
                className="expert-thread-back"
                onClick={() => setSelected(null)}
              >
                {t('expert.backToList')}
              </button>
            ) : null}
            <PeerThread
              botId={botId}
              bot={bot}
              delivery={selected}
              onClose={() => setSelected(null)}
              onOpenReader={setReaderView}
            />
          </div>
        ) : null}
      </div>
      {readerView ? (
        <Reader
          reader={readerView.reader}
          botId={botId}
          shareSessionId={readerView.shareSessionId}
          shareMessages={readerView.shareMessages}
          onClose={() => setReaderView(null)}
        />
      ) : null}
    </ManageScaffold>
  );
}

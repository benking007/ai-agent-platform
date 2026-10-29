import { useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { useBotActivity } from '../../components/BotActivityProvider.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import BotRail from '../../components/BotRail.jsx';

export function ManageHeader({ title, onBack, extra }) {
  const { t } = useTranslation();
  return (
    <header className="manage-header">
      <button type="button" className="manage-back" aria-label={t('bot.back')} onClick={onBack}>
        ←
      </button>
      <h1 className="manage-title">{title}</h1>
      <div className="manage-header-extra">{extra || null}</div>
    </header>
  );
}

export default function ManageScaffold({
  botId,
  bots,
  title,
  backTo,
  onBack,
  children,
  narrow = true,
  drawerOpen,
  onDrawerOpen,
  onDrawerClose,
  onLogout,
}) {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { markFocused } = useBotActivity();
  useEffect(() => {
    markFocused(botId || null);
  }, [botId, markFocused]);
  const handleBack = () => {
    if (typeof onBack === 'function') {
      onBack();
      return;
    }
    if (backTo) navigate(backTo);
    else navigate(-1);
  };
  return (
    <div className="app-shell chat-shell manage-shell">
      <div className="chat-body">
        <BotRail
          bots={bots}
          activeId={botId}
          open={drawerOpen}
          onClose={onDrawerClose}
          onLogout={onLogout}
        />
        <div className="chat-main manage-main">
          <button
            type="button"
            className="rail-toggle"
            aria-label={t('chat.sessionList')}
            onClick={onDrawerOpen}
          >
            ☰
          </button>
          <div className={narrow ? 'manage-card' : 'manage-wide'}>
            <ManageHeader title={title} onBack={handleBack} />
            {children}
          </div>
        </div>
      </div>
    </div>
  );
}

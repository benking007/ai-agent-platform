import ErrorNotice from '../../components/ErrorNotice.jsx';
import { useNavigate, useOutletContext } from 'react-router-dom';
import { useTranslation } from '../../components/PreferencesProvider.jsx';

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
  title,
  backTo,
  onBack,
  children,
  narrow = true,
  centered = false,
}) {
  const navigate = useNavigate();
  const { directoryError, retryDirectory } = useOutletContext();
  const handleBack = () => {
    if (typeof onBack === 'function') {
      onBack();
      return;
    }
    if (backTo) navigate(backTo);
    else navigate(-1);
  };
  return (
    <div className={`chat-main manage-main${centered ? ' manage-main-centered' : ''}`}>
      <div className={narrow ? 'manage-card' : 'manage-wide'}>
        <ManageHeader title={title} onBack={handleBack} />
        {directoryError ? <ErrorNotice error={directoryError} onRetry={retryDirectory} /> : null}
        {children}
      </div>
    </div>
  );
}

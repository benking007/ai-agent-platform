import { useParams } from 'react-router-dom';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

export default function ManagePlaceholder({ title }) {
  const { t } = useTranslation();
  const { id: botId } = useParams();

  return (
    <ManageScaffold
      title={title}
      backTo={`/${botId}/manage`}
    >
      <div className="manage-placeholder">
        <p>{t('manage.comingSoon')}</p>
        <p className="manage-muted">{t('manage.comingSoonBody')}</p>
      </div>
    </ManageScaffold>
  );
}

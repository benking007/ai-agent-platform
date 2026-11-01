import { accountSettingsText } from '../lib/accountSettingsStrings.js';
import { useTranslation } from './PreferencesProvider.jsx';
import SettingsModalFrame from './SettingsModalFrame.jsx';
import '../settings.css';

/** Lazy-load placeholder that reuses SettingsModalFrame so width matches SettingsDialog. */
export default function SettingsLoadingShell({ title, onClose }) {
  const { language } = useTranslation();
  const text = (key) => accountSettingsText(language, key);
  return (
    <SettingsModalFrame
      title={title || text('general')}
      onClose={onClose}
      closeLabel={text('close')}
      sidebar={(
        <>
          <div className="settings-nav-title">{text('settings')}</div>
          <button type="button" className="settings-nav-item active" aria-current="page" disabled>{text('general')}</button>
        </>
      )}
    >
      <p className="settings-notice" role="status">{text('loading')}</p>
    </SettingsModalFrame>
  );
}

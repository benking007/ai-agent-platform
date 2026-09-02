import { useEffect, useState } from 'react';
import { automationAdminApi, readCachedUser, userApi } from '../api/client.js';
import AppShell from '../components/AppShell.jsx';
import AutomationEngineConfigForm from '../components/AutomationEngineConfigForm.jsx';
import AutomationStats from '../components/AutomationStats.jsx';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';
import '../styles/automations.css';
import '../styles/notifications.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

export default function AutomationAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [toast, setToast] = useState('');

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user');
        setRole(nextRole);
        setRoleError('');
      })
      .catch((error) => {
        if (cancelled) return;
        setRole('user');
        setRoleError(error.message || t('admin.roleRefreshFailed'));
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  const showToast = (text) => {
    setToast(text);
    window.setTimeout(() => setToast(''), 2800);
  };

  return (
    <AppShell>
      <div className="admin-page page-wrap auto-page">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.automationsAccessDenied')}</h1>
            <p>{t('admin.automationsAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <div className="dashboard-header">
              <div>
                <h1 className="page-title">{t('admin.automationsTitle')}</h1>
                <p className="page-sub">{t('admin.automationsSubtitle')}</p>
              </div>
            </div>
            <AutomationStats
              api={automationAdminApi}
              hintKey="automations.statsAdminHint"
              idPrefix="admin-automation-stats"
              titleKey="admin.automationOperationsSection"
            />
            <AutomationEngineConfigForm
              showToast={showToast}
              titleKey="admin.automationEngineSection"
            />
          </>
        )}
      </div>
      {toast && <div className="auto-toast">{toast}</div>}
    </AppShell>
  );
}

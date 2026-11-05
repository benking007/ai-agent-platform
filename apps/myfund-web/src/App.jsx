import { Component, lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { api, getToken, setMaintenanceHandler } from './api/client.js';
import DataPlatformAuthorization from '../../shared/data-platform/DataPlatformAuthorization.jsx';
import { authorizationReturn } from '../../shared/data-platform/authorization.js';
import MaintenancePage from './components/MaintenancePage.jsx';
import { useTranslation } from './lib/i18n.js';

const Login = lazy(() => import('./pages/Login.jsx'));
const Register = lazy(() => import('./pages/Register.jsx'));
const OAuthCallback = lazy(() => import('./pages/OAuthCallback.jsx'));
const GoogleBind = lazy(() => import('./pages/GoogleBind.jsx'));
const DesktopGoogleComplete = lazy(() => import('./pages/DesktopGoogleComplete.jsx'));
const ForgotPassword = lazy(() => import('./pages/ForgotPassword.jsx'));
const NewTask = lazy(() => import('./pages/NewTask.jsx'));
const Landing = lazy(() => import('./pages/Landing.jsx'));
const Watchlist = lazy(() => import('./pages/Watchlist.jsx'));
const Chat = lazy(() => import('./pages/Chat.jsx'));
const Automations = lazy(() => import('./pages/Automations.jsx'));
const SkillPubs = lazy(() => import('./pages/SkillPubs.jsx'));
const AutomationEditor = lazy(() => import('./pages/AutomationEditor.jsx'));
const Artifacts = lazy(() => import('./pages/Artifacts.jsx'));
const TemplatesAdmin = lazy(() => import('./pages/TemplatesAdmin.jsx'));
const ModelsAdmin = lazy(() => import('./pages/ModelsAdmin.jsx'));
const MybotModelsAdmin = lazy(() => import('./pages/MybotModelsAdmin.jsx'));
const SubagentsAdmin = lazy(() => import('./pages/SubagentsAdmin.jsx'));
const FactorsAdmin = lazy(() => import('./pages/FactorsAdmin.jsx'));
const AutomationAdmin = lazy(() => import('./pages/AutomationAdmin.jsx'));
const AutomationEngineAdmin = lazy(() => import('./pages/AutomationEngineAdmin.jsx'));
const ChatGateAdmin = lazy(() => import('./pages/ChatGateAdmin.jsx'));
const HarnessConfig = lazy(() => import('./pages/HarnessConfig.jsx'));
const SettingsAdmin = lazy(() => import('./pages/SettingsAdmin.jsx'));
const MemoAdmin = lazy(() => import('./pages/MemoAdmin.jsx'));
const AgentsFilesAdmin = lazy(() => import('./pages/AgentsFilesAdmin.jsx'));
const AgentPromptTemplatesAdmin = lazy(() => import('./pages/AgentPromptTemplatesAdmin.jsx'));
const GuidesAdmin = lazy(() => import('./pages/GuidesAdmin.jsx'));
const SkillsAdmin = lazy(() => import('./pages/SkillsAdmin.jsx'));
const HardRulesAdmin = lazy(() => import('./pages/HardRulesAdmin.jsx'));
const BadcaseAdmin = lazy(() => import('./pages/BadcaseAdmin.jsx'));
const IndexAdmin = lazy(() => import('./pages/IndexAdmin.jsx'));
const UsersAdmin = lazy(() => import('./pages/UsersAdmin.jsx'));
const RouteAdmin = lazy(() => import('./pages/RouteAdmin.jsx'));
const Settings = lazy(() => import('./pages/Settings.jsx'));
const Account = lazy(() => import('./pages/Account.jsx'));
const SharePage = lazy(() => import('./pages/SharePage.jsx'));
const DesktopQA = import.meta.env.DEV ? lazy(() => import('./desktop/DesktopQA.jsx')) : null;
const authorizeDataPlatform = (body) => api.post('/auth/data-platform/authorize', body);

function PageLoadingFallback() {
  const { t } = useTranslation();
  return (
    <main className="route-loading" role="status" aria-live="polite">
      <span className="route-loading-spinner" aria-hidden="true" />
      <span>{t('common.loading')}</span>
    </main>
  );
}

function PageCrashFallback() {
  const { t } = useTranslation();
  return (
    <main className="page-crash" role="alert">
      <div className="page-crash-card">
        <h1 className="page-title">{t('common.pageCrashTitle')}</h1>
        <p className="page-sub">{t('common.pageCrashHint')}</p>
        <button type="button" className="btn-primary" onClick={() => { location.reload(); }}>
          {t('common.pageCrashReload')}
        </button>
      </div>
    </main>
  );
}

class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  render() {
    if (this.state.hasError) return <PageCrashFallback />;
    return this.props.children;
  }
}

function RequireAuth({ children }) {
  const location = useLocation();
  if (!getToken()) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  return children;
}

function HomeRoute() {
  const pendingAuthorization = getToken() ? authorizationReturn() : '';
  if (pendingAuthorization) return <Navigate to={pendingAuthorization} replace />;
  return getToken() ? <NewTask /> : window.myfundDesktop ? <Navigate to="/login" replace /> : <Landing />;
}

export default function App() {
  const [maintenance, setMaintenance] = useState(false);
  const [retrying, setRetrying] = useState(false);

  useEffect(() => {
    setMaintenanceHandler(() => setMaintenance(true));
    return () => setMaintenanceHandler(() => {});
  }, []);

  const handleRetry = useCallback(async () => {
    setRetrying(true);
    try {
      await api.get('/health', { auth: false });
      setMaintenance(false);
    } catch {
      // 仍为 503 维护或网络失败：留在维护页，下次 503 才会再次触发
    } finally {
      setRetrying(false);
    }
  }, []);

  if (maintenance) {
    return <MaintenancePage onRetry={handleRetry} retrying={retrying} />;
  }

  return (
    <ErrorBoundary>
    <Suspense fallback={<PageLoadingFallback />}>
      <Routes>
      <Route path="/data-platform/authorize" element={<DataPlatformAuthorization signedIn={Boolean(getToken())} authorize={authorizeDataPlatform} />} />
      {DesktopQA && <Route path="/desktop-qa" element={<DesktopQA />} />}
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route path="/forgot" element={<ForgotPassword />} />
      <Route path="/oauth/google/callback" element={<OAuthCallback />} />
      <Route path="/oauth/google/bind" element={<GoogleBind />} />
      <Route path="/oauth/google/desktop/complete" element={<DesktopGoogleComplete />} />
      <Route path="/share/:token" element={<SharePage />} />
      <Route path="/" element={<HomeRoute />} />
      <Route
        path="/watchlist"
        element={
          <RequireAuth>
            <Watchlist />
          </RequireAuth>
        }
      />
      <Route
        path="/chat"
        element={
          <RequireAuth>
            <Chat />
          </RequireAuth>
        }
      />
      <Route
        path="/automations/new"
        element={
          <RequireAuth>
            <AutomationEditor />
          </RequireAuth>
        }
      />
      <Route
        path="/automations/:id/edit"
        element={
          <RequireAuth>
            <AutomationEditor />
          </RequireAuth>
        }
      />
      <Route
        path="/automations"
        element={
          <RequireAuth>
            <Automations />
          </RequireAuth>
        }
      />
      <Route
        path="/skillpubs"
        element={
          <RequireAuth>
            <SkillPubs />
          </RequireAuth>
        }
      />
      <Route
        path="/artifacts"
        element={
          <RequireAuth>
            <Artifacts />
          </RequireAuth>
        }
      />
      <Route
        path="/templates"
        element={
          <RequireAuth>
            <TemplatesAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/models"
        element={
          <RequireAuth>
            <ModelsAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/mybot-models"
        element={
          <RequireAuth>
            <MybotModelsAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/subagents"
        element={
          <RequireAuth>
            <SubagentsAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/factors"
        element={
          <RequireAuth>
            <FactorsAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/automations"
        element={
          <RequireAuth>
            <AutomationAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/harness"
        element={
          <RequireAuth>
            <HarnessConfig />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/mybot-memo"
        element={
          <RequireAuth>
            <MemoAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/settings"
        element={
          <RequireAuth>
            <SettingsAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/automation-engine"
        element={
          <RequireAuth>
            <AutomationEngineAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/chat-gates"
        element={
          <RequireAuth>
            <ChatGateAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/agents-files"
        element={
          <RequireAuth>
            <AgentsFilesAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/agent-prompt-templates"
        element={
          <RequireAuth>
            <AgentPromptTemplatesAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/guides"
        element={
          <RequireAuth>
            <GuidesAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/skills"
        element={
          <RequireAuth>
            <SkillsAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/hard-rules"
        element={
          <RequireAuth>
            <HardRulesAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/badcases"
        element={
          <RequireAuth>
            <BadcaseAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/route"
        element={
          <RequireAuth>
            <RouteAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/index-files"
        element={
          <RequireAuth>
            <IndexAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/admin/users"
        element={
          <RequireAuth>
            <UsersAdmin />
          </RequireAuth>
        }
      />
      <Route
        path="/settings"
        element={
          <RequireAuth>
            <Settings />
          </RequireAuth>
        }
      />
      <Route
        path="/settings/notifications"
        element={
          <RequireAuth>
            <Settings />
          </RequireAuth>
        }
      />
      <Route
        path="/account"
        element={
          <RequireAuth>
            <Account />
          </RequireAuth>
        }
      />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
    </ErrorBoundary>
  );
}

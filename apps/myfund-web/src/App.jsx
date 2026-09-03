import { useCallback, useEffect, useState } from 'react';
import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { api, getToken, setMaintenanceHandler } from './api/client.js';
import MaintenancePage from './components/MaintenancePage.jsx';
import Login from './pages/Login.jsx';
import Register from './pages/Register.jsx';
import OAuthCallback from './pages/OAuthCallback.jsx';
import GoogleBind from './pages/GoogleBind.jsx';
import ForgotPassword from './pages/ForgotPassword.jsx';
import NewTask from './pages/NewTask.jsx';
import Watchlist from './pages/Watchlist.jsx';
import Chat from './pages/Chat.jsx';
import Automations from './pages/Automations.jsx';
import Artifacts from './pages/Artifacts.jsx';
import TemplatesAdmin from './pages/TemplatesAdmin.jsx';
import ModelsAdmin from './pages/ModelsAdmin.jsx';
import AutomationAdmin from './pages/AutomationAdmin.jsx';
import AutomationEngineAdmin from './pages/AutomationEngineAdmin.jsx';
import ChatGateAdmin from './pages/ChatGateAdmin.jsx';
import AgentsFilesAdmin from './pages/AgentsFilesAdmin.jsx';
import GuidesAdmin from './pages/GuidesAdmin.jsx';
import HardRulesAdmin from './pages/HardRulesAdmin.jsx';
import IndexAdmin from './pages/IndexAdmin.jsx';
import UsersAdmin from './pages/UsersAdmin.jsx';
import Settings from './pages/Settings.jsx';
import Account from './pages/Account.jsx';

function RequireAuth({ children }) {
  const location = useLocation();
  if (!getToken()) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  return children;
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
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route path="/forgot" element={<ForgotPassword />} />
      <Route path="/oauth/google/callback" element={<OAuthCallback />} />
      <Route path="/oauth/google/bind" element={<GoogleBind />} />
      <Route
        path="/"
        element={
          <RequireAuth>
            <NewTask />
          </RequireAuth>
        }
      />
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
        path="/automations"
        element={
          <RequireAuth>
            <Automations />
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
        path="/admin/automations"
        element={
          <RequireAuth>
            <AutomationAdmin />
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
        path="/admin/guides"
        element={
          <RequireAuth>
            <GuidesAdmin />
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
  );
}

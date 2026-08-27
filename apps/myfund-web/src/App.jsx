import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { getToken } from './api/client.js';
import Login from './pages/Login.jsx';
import Register from './pages/Register.jsx';
import NewTask from './pages/NewTask.jsx';
import Watchlist from './pages/Watchlist.jsx';
import Chat from './pages/Chat.jsx';
import Automations from './pages/Automations.jsx';
import Artifacts from './pages/Artifacts.jsx';
import Settings from './pages/Settings.jsx';

function RequireAuth({ children }) {
  const location = useLocation();
  if (!getToken()) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  return children;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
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
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

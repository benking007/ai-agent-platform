import { Navigate, Route, Routes, useNavigate } from 'react-router-dom';
import { getToken } from './api.js';
import Chat from './pages/Chat.jsx';
import Login from './pages/Login.jsx';
import NewBot from './pages/NewBot.jsx';

function Private({ children }) {
  if (!getToken()) return <Navigate to="/login" replace />;
  return children;
}

export default function App() {
  const navigate = useNavigate();
  return (
    <Routes>
      <Route
        path="/login"
        element={getToken() ? <Navigate to="/" replace /> : (
          <Login onDone={() => navigate('/', { replace: true })} />
        )}
      />
      <Route
        path="/new"
        element={(
          <Private>
            <NewBot />
          </Private>
        )}
      />
      <Route
        path="/:id"
        element={(
          <Private>
            <Chat />
          </Private>
        )}
      />
      <Route
        path="/"
        element={(
          <Private>
            <Chat />
          </Private>
        )}
      />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

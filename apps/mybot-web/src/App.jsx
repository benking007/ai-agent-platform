import { Navigate, Route, Routes, useNavigate } from 'react-router-dom';
import { getToken } from './api.js';
import Chat from './pages/Chat.jsx';
import Login from './pages/Login.jsx';
import NewBot from './pages/NewBot.jsx';
import BotManageHome from './pages/manage/BotManageHome.jsx';
import BotEdit from './pages/manage/BotEdit.jsx';
import ExpertAnalysis from './pages/manage/ExpertAnalysis.jsx';
import ManagePlaceholder from './pages/manage/ManagePlaceholder.jsx';
import ScheduleList from './pages/manage/ScheduleList.jsx';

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
        path="/:botId/manage/expert"
        element={(
          <Private>
            <ExpertAnalysis />
          </Private>
        )}
      />
      <Route
        path="/:botId/manage/edit"
        element={(
          <Private>
            <BotEdit />
          </Private>
        )}
      />
      <Route
        path="/:botId/manage/schedules"
        element={(
          <Private>
            <ScheduleList />
          </Private>
        )}
      />
      <Route
        path="/:botId/manage/library"
        element={(
          <Private>
            <ManagePlaceholder title="资料库" />
          </Private>
        )}
      />
      <Route
        path="/:botId/manage"
        element={(
          <Private>
            <BotManageHome />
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

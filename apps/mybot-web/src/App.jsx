import { Navigate, Outlet, Route, Routes, useNavigate } from 'react-router-dom';
import { getToken } from './api.js';
import BotActivityProvider from './components/BotActivityProvider.jsx';
import Chat from './pages/Chat.jsx';
import ConnectorOAuthDone from './pages/ConnectorOAuthDone.jsx';
import Connectors from './pages/Connectors.jsx';
import Login from './pages/Login.jsx';
import NewBot from './pages/NewBot.jsx';
import BotManageHome from './pages/manage/BotManageHome.jsx';
import BotEdit from './pages/manage/BotEdit.jsx';
import ExpertAnalysis from './pages/manage/ExpertAnalysis.jsx';
import LibraryList from './pages/manage/LibraryList.jsx';
import MemoList from './pages/manage/MemoList.jsx';
import ScheduleList from './pages/manage/ScheduleList.jsx';

function Authed() {
  if (!getToken()) return <Navigate to="/login" replace />;
  return (
    <BotActivityProvider>
      <Outlet />
    </BotActivityProvider>
  );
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
      <Route element={<Authed />}>
        <Route path="/new" element={<NewBot />} />
        <Route path="/connectors/oauth/done" element={<ConnectorOAuthDone />} />
        <Route path="/connectors" element={<Connectors />} />
        <Route path="/:botId/manage/expert" element={<ExpertAnalysis />} />
        <Route path="/:botId/manage/edit" element={<BotEdit />} />
        <Route path="/:botId/manage/schedules" element={<ScheduleList />} />
        <Route path="/:botId/manage/memos" element={<MemoList />} />
        <Route path="/:botId/manage/library" element={<LibraryList />} />
        <Route path="/:botId/manage" element={<BotManageHome />} />
        <Route path="/:id" element={<Chat />} />
        <Route path="/" element={<Chat />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

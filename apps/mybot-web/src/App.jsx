import { lazy, Suspense } from 'react';
import { Navigate, Outlet, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom';
import { getToken, request } from './api.js';
import DataPlatformAuthorization from '../../shared/data-platform/DataPlatformAuthorization.jsx';
import { authorizationReturn } from '../../shared/data-platform/authorization.js';
import BotActivityProvider from './components/BotActivityProvider.jsx';
import InstrumentDetailsProvider from './features/investment/InstrumentDetailsProvider.jsx';
import Chat from './pages/Chat.jsx';
import ConnectorOAuthDone from './pages/ConnectorOAuthDone.jsx';
import Connectors from './pages/Connectors.jsx';
import Login from './pages/Login.jsx';
import BotManageHome from './pages/manage/BotManageHome.jsx';
import BotEdit from './pages/manage/BotEdit.jsx';
import BotWorkAgreement from './pages/manage/BotWorkAgreement.jsx';
import LibraryList from './pages/manage/LibraryList.jsx';
import MemoList from './pages/manage/MemoList.jsx';
import ScheduleList from './pages/manage/ScheduleList.jsx';
import ShareList from './pages/manage/ShareList.jsx';
import ApprovalSettings from './pages/manage/ApprovalSettings.jsx';
import PublicPageShare from './pages/PublicPageShare.jsx';
const PublicMicroShare = lazy(() => import('./features/microResearch/PublicMicroShare.jsx'));
const AdminApp = lazy(() => import('./features/admin/AdminApp.jsx'));

const authorizeDataPlatform = (body) => request('/api/auth/data-platform/authorize', { method: 'POST', body });

function Authed() {
  if (!getToken()) return <Navigate to="/login" replace />;
  return (
    <BotActivityProvider>
      <InstrumentDetailsProvider><Outlet /></InstrumentDetailsProvider>
    </BotActivityProvider>
  );
}

function LegacySchedulesRedirect() {
  const { id } = useParams();
  return <Navigate to={`/${encodeURIComponent(id || '')}/manage/routines`} replace />;
}

export default function App() {
  const navigate = useNavigate();
  const location = useLocation();
  const pendingAuthorization = getToken() && location.pathname === '/' ? authorizationReturn() : '';
  if (pendingAuthorization) return <Navigate to={pendingAuthorization} replace />;
  return (
    <Routes>
      <Route path="/data-platform/authorize" element={<DataPlatformAuthorization signedIn={Boolean(getToken())} authorize={authorizeDataPlatform} />} />
      <Route path="/share/:token" element={<PublicPageShare />} />
      <Route path="/micro-share/:token" element={<Suspense fallback={<main className="micro-public-page" aria-busy="true" />}><PublicMicroShare /></Suspense>} />
      <Route
        path="/login"
        element={getToken() ? <Navigate to="/" replace /> : (
          <Login onDone={() => navigate('/', { replace: true })} />
        )}
      />
      <Route element={<Authed />}>
        <Route path="/new" element={<Chat creating />} />
        <Route path="/connectors/oauth/done" element={<ConnectorOAuthDone />} />
        <Route path="/connectors" element={<Connectors />} />
        <Route path="/admin/:section?" element={<Suspense fallback={<main className="admin-boot" aria-busy="true" />}><AdminApp /></Suspense>} />
        <Route path="/:id?" element={<Chat />}>
          <Route path="manage/edit" element={<BotEdit />} />
          <Route path="manage/work-agreement" element={<BotWorkAgreement />} />
          <Route path="manage/routines" element={<ScheduleList />} />
          <Route path="manage/schedules" element={<LegacySchedulesRedirect />} />
          <Route path="manage/memos" element={<MemoList />} />
          <Route path="manage/library" element={<LibraryList />} />
          <Route path="manage/shares" element={<ShareList />} />
          <Route path="manage/approvals" element={<ApprovalSettings />} />
          <Route path="manage" element={<BotManageHome />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

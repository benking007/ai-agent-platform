import { Navigate, useParams } from 'react-router-dom';

/** Old bookmarks now open this Bot's history modal, never expert-call lineage. */
export default function LegacyAnalysisHistoryRoute() {
  const { id: botId } = useParams();
  return <Navigate to={`/${encodeURIComponent(botId)}/manage?analysis=history`} replace />;
}

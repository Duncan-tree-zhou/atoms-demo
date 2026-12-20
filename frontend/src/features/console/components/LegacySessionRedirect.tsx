import { Navigate, useParams } from 'react-router';
import { sessionSiteConfigPath } from '../console-link';

/**
 * Redirects the retired `/admin/sessions/:sessionId` bookmark route to the
 * console session's Site config tab (or the console root when no id is given).
 */
export function LegacySessionRedirect() {
  const { sessionId } = useParams<{ sessionId: string }>();
  if (sessionId === undefined || sessionId.trim() === '') {
    return <Navigate replace to="/" />;
  }
  return <Navigate replace to={sessionSiteConfigPath(sessionId)} />;
}

import { authHandlers } from './auth';
import { sessionsHandlers } from './sessions';

export {
  authHandlers,
  authLoginUrl,
  authLogoutUrl,
  authMeUrl,
  configureMockAuth,
  getMockAuthUser,
  MOCK_FIXTURE_PASSWORD,
  type MockAuthConfig,
  type MockAuthLoginFailure,
  type MockAuthLogoutFailure,
  type MockAuthMeFailure,
  type MockAuthUser,
  resetMockAuth,
  setMockAuthUser,
} from './auth';
export {
  configureMockSessions,
  type MockSessionDataSeed,
  type MockSessionSeed,
  type MockSessionsConfig,
  resetMockStore,
  seedMockSession,
} from './sessions';

export const handlers = [...authHandlers, ...sessionsHandlers];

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
  configureMockAdmin,
  configureMockSessions,
  type MockAdminConfig,
  type MockSessionAssetsSeed,
  type MockSessionDataSeed,
  type MockSessionNotificationsSeed,
  type MockSessionSeed,
  type MockSessionStatsSeed,
  type MockSessionsConfig,
  type MockSessionUsageSeed,
  type MockShareSeed,
  resetMockStore,
  seedMockSession,
} from './sessions';

export const handlers = [...authHandlers, ...sessionsHandlers];

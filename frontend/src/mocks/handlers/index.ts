import { adminHandlers } from './admin';
import { authHandlers } from './auth';
import { sessionsHandlers } from './sessions';

export {
  adminHandlers,
  adminOverviewUrl,
  adminSessionsUrl,
  adminUsageSessionsUrl,
  adminUsersUrl,
  configureMockAdminRuntime,
  type MockAdminRuntimeState,
  resetMockAdminRuntime,
} from './admin';
export {
  authChangePasswordUrl,
  authHandlers,
  authLoginUrl,
  authLogoutUrl,
  authMeUrl,
  configureMockAuth,
  deleteMockAccountRecord,
  getMockAccountById,
  getMockAccounts,
  getMockAuthUser,
  MOCK_ADMIN_ID,
  MOCK_ADMIN_USER,
  MOCK_FIXTURE_PASSWORD,
  MOCK_FIXTURE_USER,
  MOCK_USER_ID,
  type MockAccountRecord,
  type MockAuthChangePasswordFailure,
  type MockAuthConfig,
  type MockAuthLoginFailure,
  type MockAuthLogoutFailure,
  type MockAuthMeFailure,
  type MockAuthUser,
  resetMockAuth,
  seedMockAccount,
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

export const handlers = [
  ...authHandlers,
  ...adminHandlers,
  ...sessionsHandlers,
];

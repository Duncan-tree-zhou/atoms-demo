import { worker } from '@/mocks/browser';
import {
  resetMockAdminRuntime,
  resetMockAuth,
  resetMockStore,
} from '@/mocks/handlers';
import { expectNoUnhandledRequests, failUnhandledFrame } from './msw-unhandled';

beforeAll(async () => {
  await worker.start({ quiet: true, onUnhandledFrame: failUnhandledFrame });
});

afterEach(() => {
  worker.resetHandlers();
  localStorage.clear();
  sessionStorage.clear();
  resetMockStore();
  resetMockAdminRuntime();
  resetMockAuth();
  vi.unstubAllGlobals();
  expectNoUnhandledRequests();
});

afterAll(async () => {
  // A request sent after the last test's afterEach
  expectNoUnhandledRequests();
});

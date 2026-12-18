import { worker } from '@/mocks/browser';
import { resetMockStore } from '@/mocks/handlers';
import { expectNoUnhandledRequests, failUnhandledFrame } from './msw-unhandled';

beforeAll(async () => {
  await worker.start({ quiet: true, onUnhandledFrame: failUnhandledFrame });
});

afterEach(() => {
  worker.resetHandlers();
  localStorage.clear();
  resetMockStore();
  vi.unstubAllGlobals();
  expectNoUnhandledRequests();
});

afterAll(() => {
  // A request sent after the last test's afterEach
  expectNoUnhandledRequests();
});

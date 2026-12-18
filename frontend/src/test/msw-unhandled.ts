import { HttpNetworkFrame } from 'msw/experimental';

const unhandledRequests: string[] = [];

export function failUnhandledFrame({
  frame,
}: {
  frame: { protocol: string; data: unknown };
}) {
  const request =
    frame instanceof HttpNetworkFrame ? frame.data.request : undefined;
  if (request) {
    const url = new URL(request.url);
    // Let the app shell, dev-server modules and MSW worker pass quietly
    if (
      url.origin === globalThis.location?.origin &&
      !url.pathname.startsWith('/api/')
    ) {
      return;
    }
  }
  const description = request
    ? `${request.method} ${request.url}`
    : frame.protocol;
  unhandledRequests.push(description);
  throw new Error(`No MSW handler for ${description}`);
}

export function expectNoUnhandledRequests() {
  expect(
    unhandledRequests.splice(0),
    'Requests without an MSW handler',
  ).toEqual([]);
}

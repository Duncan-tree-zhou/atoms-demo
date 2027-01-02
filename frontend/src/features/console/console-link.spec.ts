import { parseConsoleDeepLink, sessionSiteConfigPath } from './console-link';

describe('Console deep links', () => {
  test('Should default to no selected session and the Chat tab', () => {
    expect(parseConsoleDeepLink('')).toEqual({
      sessionId: null,
      tab: 'chat',
    });
    expect(parseConsoleDeepLink('?from=session')).toEqual({
      sessionId: null,
      tab: 'chat',
    });
    expect(parseConsoleDeepLink('?session=%20%20&tab=unknown')).toEqual({
      sessionId: null,
      tab: 'chat',
    });
  });

  test('Should parse selected session and supported tabs safely', () => {
    expect(parseConsoleDeepLink('?session=abc-123&tab=site-config')).toEqual({
      sessionId: 'abc-123',
      tab: 'site-config',
    });
    expect(parseConsoleDeepLink('?tab=data')).toEqual({
      sessionId: null,
      tab: 'data',
    });
    expect(parseConsoleDeepLink('?session=abc-123&tab=assets')).toEqual({
      sessionId: 'abc-123',
      tab: 'assets',
    });
    expect(parseConsoleDeepLink('?session=abc-123&tab=preview')).toEqual({
      sessionId: 'abc-123',
      tab: 'preview',
    });
    expect(parseConsoleDeepLink('?session=%20abc%20')).toEqual({
      sessionId: 'abc',
      tab: 'chat',
    });
  });

  test('Should build encoded Site config deep-link paths', () => {
    expect(sessionSiteConfigPath('session id/1')).toBe(
      '/?session=session%20id%2F1&tab=site-config',
    );
  });
});

import {
  buildApiUrl,
  buildWsUrl,
  DEFAULT_API_BASE,
  normalizeApiBase,
} from './urls';

describe('Console URLs', () => {
  test('Should default to the same-origin /api base', () => {
    expect(DEFAULT_API_BASE).toBe('/api');
    expect(normalizeApiBase(undefined)).toBe('/api');
    expect(normalizeApiBase('   ')).toBe('/api');
    expect(normalizeApiBase('/api/')).toBe('/api');
    expect(normalizeApiBase('https://atoms.test/api//')).toBe(
      'https://atoms.test/api',
    );
    expect(buildApiUrl('/api', '/sessions')).toBe('/api/sessions');
    expect(buildApiUrl('/api/', 'sessions/s1')).toBe('/api/sessions/s1');
  });

  test('Should derive the WebSocket URL from the page origin for a relative base', () => {
    expect(
      buildWsUrl('/api', 'session-1', {
        protocol: 'http:',
        host: '127.0.0.1:4173',
      }),
    ).toBe('ws://127.0.0.1:4173/api/sessions/session-1/ws');

    expect(
      buildWsUrl('/api/', 'a b', {
        protocol: 'https:',
        host: 'atoms.treezh.com',
      }),
    ).toBe('wss://atoms.treezh.com/api/sessions/a%20b/ws');
  });

  test('Should convert an absolute HTTP(S) API base to ws(s)', () => {
    expect(
      buildWsUrl('http://api.local:8080/api', 's1', {
        protocol: 'https:',
        host: 'console.test',
      }),
    ).toBe('ws://api.local:8080/api/sessions/s1/ws');

    expect(
      buildWsUrl('https://api.atoms.test/v1/api/', 's1', {
        protocol: 'http:',
        host: 'console.test',
      }),
    ).toBe('wss://api.atoms.test/v1/api/sessions/s1/ws');

    expect(
      buildWsUrl('https://api.atoms.test', 's1', {
        protocol: 'http:',
        host: 'console.test',
      }),
    ).toBe('wss://api.atoms.test/sessions/s1/ws');
  });
});

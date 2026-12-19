import {
  DEFAULT_NEXT_PATH,
  loginPathFor,
  nextParamFromSearch,
  sanitizeNext,
} from './next';

describe('Auth next sanitization', () => {
  test('Should honor safe same-origin relative paths', () => {
    for (const safe of [
      '/',
      '/sessions/abc',
      '/sessions/abc?tab=data',
      '/sessions/abc?tab=data#records',
      '/a/b/c?x=1&y=2',
      '/trailing/',
      '/encoded%20space',
    ]) {
      expect(sanitizeNext(safe), safe).toBe(safe);
    }
  });

  test('Should reject absolute, protocol-relative, scheme and whitespace values', () => {
    for (const unsafe of [
      undefined,
      null,
      '',
      '   ',
      ' /',
      '/ ',
      '////evil.com',
      '//evil.com',
      'https://evil.com',
      'http://evil.com',
      'javascript:alert(1)',
      'data:text/html,<h1>hi</h1>',
      'ftp://evil.com',
      'evil.com',
      '/\\evil.com',
      '\\/evil.com',
      '/\t/evil.com',
      '/foo\nbar',
      '/foo\rbar',
      '/foo bar',
      '/foo?next=https://evil.com',
      '/%ZZ',
    ]) {
      expect(sanitizeNext(unsafe), String(unsafe)).toBe(DEFAULT_NEXT_PATH);
    }
  });

  test('Should reject encoded, dot-segment and double-encoded variants', () => {
    for (const unsafe of [
      '/%5cevil.com',
      '/%5Cevil.com',
      '/%09/evil.com',
      '/%0a/evil.com',
      '/%0d/evil.com',
      '/%00/evil.com',
      '/%2f%2fevil.com',
      '/%2F%2Fevil.com',
      '/%252f%252fevil.com',
      '/%25255cevil.com',
      '/./',
      '/../',
      '/a/../b',
      '/a/%2e%2e/b',
      '/a%2f..%2fb',
      '/a/./b',
    ]) {
      expect(sanitizeNext(unsafe), unsafe).toBe(DEFAULT_NEXT_PATH);
    }
  });

  test('Should treat self-referential /login next values as the root path', () => {
    for (const self of [
      '/login',
      '/login/',
      '/login//',
      '/login?next=%2F',
      '/login?next=%2Fsessions%2Fabc',
      '/login#section',
      '/login/?next=%2F',
      '/LOGIN',
      '/Login?next=%2F',
      '/login%2F',
      '/login%3Fnext%3D%2Fsessions',
    ]) {
      expect(sanitizeNext(self), self).toBe(DEFAULT_NEXT_PATH);
    }
  });

  test('Should build the login path with an encoded current path and search', () => {
    expect(loginPathFor('/')).toBe('/login?next=%2F');
    expect(loginPathFor('/', '?tab=data')).toBe('/login?next=%2F%3Ftab%3Ddata');
    expect(loginPathFor('/sessions/abc', '?tab=data')).toBe(
      '/login?next=%2Fsessions%2Fabc%3Ftab%3Ddata',
    );
    expect(loginPathFor('')).toBe('/login?next=%2F');
  });

  test('Should sanitize the next query parameter', () => {
    expect(nextParamFromSearch('')).toBe('/');
    expect(nextParamFromSearch('?next=%2Fsessions%2Fabc%3Ftab%3Ddata')).toBe(
      '/sessions/abc?tab=data',
    );
    expect(nextParamFromSearch('?next=https%3A%2F%2Fevil.com')).toBe('/');
    expect(nextParamFromSearch('?next=%2F%2Fevil.com')).toBe('/');
    expect(nextParamFromSearch('?next=%2F%5Cevil.com')).toBe('/');
    expect(nextParamFromSearch('?next=%2Flogin')).toBe('/');
    expect(nextParamFromSearch('?next=%2Flogin%3Fnext%3D%2Fsessions')).toBe(
      '/',
    );
  });
});

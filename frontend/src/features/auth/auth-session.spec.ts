import {
  bumpAuthEpoch,
  currentAuthEpoch,
  notifyUnauthorized,
  setUnauthorizedHandler,
} from './auth-session';

describe('Auth session unauthorized handler', () => {
  test('Should notify registered listeners and stop after unregistering', () => {
    const calls: string[] = [];
    const unregisterA = setUnauthorizedHandler(() => calls.push('a'));
    const unregisterB = setUnauthorizedHandler(() => calls.push('b'));

    notifyUnauthorized();
    expect(calls).toEqual(['a', 'b']);

    unregisterA();
    unregisterA();
    notifyUnauthorized();
    expect(calls).toEqual(['a', 'b', 'b']);

    unregisterB();
    notifyUnauthorized();
    expect(calls).toEqual(['a', 'b', 'b']);
  });

  test('Should ignore unauthorized notifications from a stale auth epoch', () => {
    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('current'));
    const staleEpoch = currentAuthEpoch();

    bumpAuthEpoch();
    notifyUnauthorized(staleEpoch);
    expect(calls).toEqual([]);

    notifyUnauthorized(currentAuthEpoch());
    expect(calls).toEqual(['current']);
    unregister();
  });
});

import {
  bumpAuthEpoch,
  currentAuthEpoch,
  hasInFlightAuthRotation,
  notifyUnauthorized,
  runAuthRotation,
  setUnauthorizedHandler,
  waitForAuthRotation,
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

  test('Should track in-flight auth rotation and bump epoch before resolving waiters on success', async () => {
    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('logout'));
    const preEpoch = currentAuthEpoch();
    let releaseRotation: (() => void) | undefined;

    expect(hasInFlightAuthRotation()).toBe(false);
    const rotation = runAuthRotation(async () => {
      await new Promise<void>((resolve) => {
        releaseRotation = resolve;
      });
      return 'rotated';
    });
    expect(hasInFlightAuthRotation()).toBe(true);

    let observedEpochAfterWait: number | null = null;
    const waiter = waitForAuthRotation().then(() => {
      observedEpochAfterWait = currentAuthEpoch();
      notifyUnauthorized(preEpoch);
    });

    releaseRotation?.();
    await expect(rotation).resolves.toBe('rotated');
    await waiter;

    expect(hasInFlightAuthRotation()).toBe(false);
    expect(observedEpochAfterWait).toBe(preEpoch + 1);
    expect(calls).toEqual([]);
    unregister();
  });

  test('Should not bump auth epoch when auth rotation fails so genuine 401s still notify', async () => {
    const calls: string[] = [];
    const unregister = setUnauthorizedHandler(() => calls.push('logout'));
    const preEpoch = currentAuthEpoch();
    let failRotation: ((reason: Error) => void) | undefined;

    const rotation = runAuthRotation(async () => {
      await new Promise<void>((_resolve, reject) => {
        failRotation = reject;
      });
    });
    expect(hasInFlightAuthRotation()).toBe(true);

    const waiter = waitForAuthRotation().then(() => {
      notifyUnauthorized(preEpoch);
    });

    failRotation?.(new Error('revoked'));
    await expect(rotation).rejects.toThrow('revoked');
    await waiter;

    expect(hasInFlightAuthRotation()).toBe(false);
    expect(currentAuthEpoch()).toBe(preEpoch);
    expect(calls).toEqual(['logout']);
    unregister();
  });
});

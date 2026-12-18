import {
  isActiveStatus,
  isDeletionStatus,
  isSessionStatus,
  isTurnStatus,
} from './types';

describe('Session status helpers', () => {
  test('Should validate all contract session statuses including deletion states', () => {
    for (const status of [
      'idle',
      'queued',
      'generating',
      'publishing',
      'failed',
      'deleting',
      'delete_ready',
      'delete_failed',
    ]) {
      expect(isSessionStatus(status)).toBe(true);
    }
    expect(isSessionStatus('deleted')).toBe(false);
    expect(isSessionStatus(null)).toBe(false);
  });

  test('Should classify active, turn and deletion statuses carefully', () => {
    expect(isActiveStatus('queued')).toBe(true);
    expect(isActiveStatus('generating')).toBe(true);
    expect(isActiveStatus('publishing')).toBe(true);
    expect(isActiveStatus('deleting')).toBe(true);
    expect(isActiveStatus('delete_ready')).toBe(false);
    expect(isActiveStatus('delete_failed')).toBe(false);
    expect(isActiveStatus('idle')).toBe(false);

    expect(isTurnStatus('queued')).toBe(true);
    expect(isTurnStatus('generating')).toBe(true);
    expect(isTurnStatus('deleting')).toBe(false);
    expect(isTurnStatus('delete_ready')).toBe(false);

    expect(isDeletionStatus('deleting')).toBe(true);
    expect(isDeletionStatus('delete_ready')).toBe(true);
    expect(isDeletionStatus('delete_failed')).toBe(true);
    expect(isDeletionStatus('idle')).toBe(false);
    expect(isDeletionStatus('publishing')).toBe(false);
  });
});

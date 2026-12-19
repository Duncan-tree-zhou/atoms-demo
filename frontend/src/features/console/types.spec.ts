import {
  isActiveStatus,
  isAwaitingPlanStatus,
  isDeletionStatus,
  isPlanStatus,
  isSessionStatus,
  isTurnKind,
  isTurnRecordStatus,
  isTurnStatus,
  messageTurnId,
} from './types';

describe('Session status helpers', () => {
  test('Should validate all contract session statuses including awaiting_plan and deletion states', () => {
    for (const status of [
      'idle',
      'queued',
      'generating',
      'awaiting_plan',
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
    expect(isActiveStatus('awaiting_plan')).toBe(false);
    expect(isActiveStatus('publishing')).toBe(true);
    expect(isActiveStatus('deleting')).toBe(true);
    expect(isActiveStatus('delete_ready')).toBe(false);
    expect(isActiveStatus('delete_failed')).toBe(false);
    expect(isActiveStatus('idle')).toBe(false);

    expect(isTurnStatus('queued')).toBe(true);
    expect(isTurnStatus('generating')).toBe(true);
    expect(isTurnStatus('awaiting_plan')).toBe(false);
    expect(isTurnStatus('deleting')).toBe(false);
    expect(isTurnStatus('delete_ready')).toBe(false);

    expect(isAwaitingPlanStatus('awaiting_plan')).toBe(true);
    expect(isAwaitingPlanStatus('idle')).toBe(false);
    expect(isAwaitingPlanStatus(undefined)).toBe(false);

    expect(isDeletionStatus('deleting')).toBe(true);
    expect(isDeletionStatus('delete_ready')).toBe(true);
    expect(isDeletionStatus('delete_failed')).toBe(true);
    expect(isDeletionStatus('awaiting_plan')).toBe(false);
    expect(isDeletionStatus('idle')).toBe(false);
    expect(isDeletionStatus('publishing')).toBe(false);
  });

  test('Should validate plan/turn enums and message turn ids', () => {
    expect(isTurnKind('planning')).toBe(true);
    expect(isTurnKind('execution')).toBe(true);
    expect(isTurnKind('other')).toBe(false);
    expect(isTurnRecordStatus('running')).toBe(true);
    expect(isTurnRecordStatus('completed')).toBe(true);
    expect(isTurnRecordStatus('cancelled')).toBe(true);
    expect(isTurnRecordStatus('error')).toBe(true);
    expect(isTurnRecordStatus('done')).toBe(false);
    expect(isPlanStatus('pending')).toBe(true);
    expect(isPlanStatus('approved')).toBe(true);
    expect(isPlanStatus('superseded')).toBe(true);
    expect(isPlanStatus('rejected')).toBe(false);

    expect(
      messageTurnId({
        id: 'm1',
        role: 'user',
        content: 'Hi',
        turn_id: 't1',
        created_at: '2026-12-18T12:00:00Z',
      }),
    ).toBe('t1');
    expect(
      messageTurnId({
        id: 'm2',
        role: 'user',
        content: 'Hi',
        turn_id: null,
        created_at: '2026-12-18T12:00:00Z',
      }),
    ).toBeNull();
    expect(
      messageTurnId({
        id: 'm3',
        role: 'user',
        content: 'Hi',
        created_at: '2026-12-18T12:00:00Z',
      }),
    ).toBeNull();
  });
});

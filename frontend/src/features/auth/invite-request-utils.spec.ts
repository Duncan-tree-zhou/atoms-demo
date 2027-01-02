import {
  INVITE_REQUEST_NAME_MAX_LENGTH,
  INVITE_REQUEST_REASON_MAX_LENGTH,
  isValidInviteRequestEmail,
  isValidInviteRequestName,
  isValidInviteRequestReason,
  normalizeInviteRequestEmail,
  normalizeInviteRequestReason,
} from './invite-request-utils';

describe('Invite request validation helpers', () => {
  test('Should validate applicant names within 1..80 code points without ASCII controls', () => {
    expect(isValidInviteRequestName('Ada Lovelace')).toBe(true);
    expect(isValidInviteRequestName('  林知行  ')).toBe(true);
    expect(
      isValidInviteRequestName('a'.repeat(INVITE_REQUEST_NAME_MAX_LENGTH)),
    ).toBe(true);
    expect(isValidInviteRequestName('')).toBe(false);
    expect(isValidInviteRequestName('   ')).toBe(false);
    expect(
      isValidInviteRequestName('a'.repeat(INVITE_REQUEST_NAME_MAX_LENGTH + 1)),
    ).toBe(false);
    expect(isValidInviteRequestName('Ada\nLovelace')).toBe(false);
    expect(isValidInviteRequestName('Ada\x00Lovelace')).toBe(false);
  });

  test('Should normalize and validate ASCII email addresses strictly', () => {
    expect(normalizeInviteRequestEmail('  ADA@Example.COM  ')).toBe(
      'ada@example.com',
    );
    expect(isValidInviteRequestEmail('ada@example.com')).toBe(true);
    expect(isValidInviteRequestEmail('  Ada.L+beta@sub.example.co  ')).toBe(
      true,
    );
    expect(isValidInviteRequestEmail('')).toBe(false);
    expect(isValidInviteRequestEmail('not-an-email')).toBe(false);
    expect(isValidInviteRequestEmail('ada@localhost')).toBe(false);
    expect(isValidInviteRequestEmail('ada@example.com\r\nBcc:evil@x.com')).toBe(
      false,
    );
    expect(isValidInviteRequestEmail(`${'a'.repeat(65)}@example.com`)).toBe(
      false,
    );
    expect(isValidInviteRequestEmail(`a@${'b'.repeat(250)}.com`)).toBe(false);
  });

  test('Should normalize CRLF and validate reasons within 1..500 code points', () => {
    expect(normalizeInviteRequestReason('  Line 1\r\nLine 2\rLine 3  ')).toBe(
      'Line 1\nLine 2\nLine 3',
    );
    expect(isValidInviteRequestReason('Building a studio portfolio.')).toBe(
      true,
    );
    expect(isValidInviteRequestReason('Line 1\n\tLine 2')).toBe(true);
    expect(
      isValidInviteRequestReason('x'.repeat(INVITE_REQUEST_REASON_MAX_LENGTH)),
    ).toBe(true);
    expect(isValidInviteRequestReason('')).toBe(false);
    expect(isValidInviteRequestReason('   \n  ')).toBe(false);
    expect(
      isValidInviteRequestReason(
        'x'.repeat(INVITE_REQUEST_REASON_MAX_LENGTH + 1),
      ),
    ).toBe(false);
    expect(isValidInviteRequestReason('hello\x00world')).toBe(false);
    expect(isValidInviteRequestReason('hello\x07world')).toBe(false);
  });
});

import {
  codePointLength,
  generateStrongPassword,
  normalizeAdminUsername,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  validateAdminUsername,
  validateCurrentPassword,
  validateNewPassword,
} from './password-utils';

describe('Password and username validation utilities', () => {
  test('Should count Unicode code points accurately', () => {
    expect(codePointLength('abc')).toBe(3);
    expect(codePointLength('🔐🎉')).toBe(2);
    expect(codePointLength('a🔐b')).toBe(3);
  });

  test('Should normalize and validate admin usernames per contract regex', () => {
    expect(normalizeAdminUsername('  Alice_1 ')).toBe('alice_1');
    expect(validateAdminUsername('  Alice_1 ')).toBeNull();
    expect(validateAdminUsername('a1')).toBeNull();
    expect(validateAdminUsername('user.name-01_test')).toBeNull();
    expect(validateAdminUsername('a'.repeat(64))).toBeNull();

    expect(validateAdminUsername('')).toMatch(/Enter a username/i);
    expect(validateAdminUsername('   ')).toMatch(/Enter a username/i);
    expect(validateAdminUsername('a')).toMatch(/2–64/);
    expect(validateAdminUsername('_alice')).toMatch(/letter or digit/i);
    expect(validateAdminUsername('alice space')).toMatch(/2–64/);
    expect(validateAdminUsername('a'.repeat(65))).toMatch(/2–64/);
  });

  test('Should validate current and new passwords according to contract bounds', () => {
    expect(validateCurrentPassword('a')).toBeNull();
    expect(validateCurrentPassword('x'.repeat(256))).toBeNull();
    expect(validateCurrentPassword('')).toMatch(/Enter your current password/i);
    expect(validateCurrentPassword('x'.repeat(257))).toMatch(/at most 256/i);

    expect(validateNewPassword('12345678')).toBeNull();
    expect(validateNewPassword('  pass1234  ')).toBeNull();
    expect(validateNewPassword('🔐'.repeat(8))).toBeNull();
    expect(validateNewPassword('a'.repeat(PASSWORD_MAX_LENGTH))).toBeNull();

    expect(validateNewPassword('')).toMatch(/blank/i);
    expect(validateNewPassword('        ')).toMatch(/blank/i);
    expect(validateNewPassword('short')).toMatch(
      new RegExp(`${PASSWORD_MIN_LENGTH}–${PASSWORD_MAX_LENGTH}`),
    );
    expect(validateNewPassword('a'.repeat(PASSWORD_MAX_LENGTH + 1))).toMatch(
      new RegExp(`${PASSWORD_MIN_LENGTH}–${PASSWORD_MAX_LENGTH}`),
    );
  });

  test('Should generate cryptographically strong passwords using crypto.getRandomValues', () => {
    const spy = vi.spyOn(globalThis.crypto, 'getRandomValues');
    try {
      const generated = generateStrongPassword();
      expect(spy).toHaveBeenCalled();
      expect(codePointLength(generated)).toBe(20);
      expect(validateNewPassword(generated)).toBeNull();
      expect(generated).toMatch(/[A-Z]/);
      expect(generated).toMatch(/[a-z]/);
      expect(generated).toMatch(/[0-9]/);
      expect(generated).toMatch(/[!@#$%^&*\-_+=]/);

      const second = generateStrongPassword(24);
      expect(codePointLength(second)).toBe(24);
      expect(second).not.toBe(generated);
    } finally {
      spy.mockRestore();
    }
  });
});

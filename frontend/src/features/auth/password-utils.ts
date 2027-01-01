export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_LENGTH = 128;
export const CURRENT_PASSWORD_MAX_LENGTH = 256;
export const ADMIN_USERNAME_PATTERN = /^[a-z0-9][a-z0-9._-]{1,63}$/;

const UPPER_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
const LOWER_CHARS = 'abcdefghijkmnopqrstuvwxyz';
const DIGIT_CHARS = '23456789';
const SYMBOL_CHARS = '!@#$%^&*-_+=';
const ALL_PASSWORD_CHARS = `${UPPER_CHARS}${LOWER_CHARS}${DIGIT_CHARS}${SYMBOL_CHARS}`;

/** Count Unicode code points to match the backend password length contract. */
export function codePointLength(value: string): number {
  let count = 0;
  for (const _char of value) {
    count += 1;
  }
  return count;
}

export function normalizeAdminUsername(raw: string): string {
  return raw.trim().toLowerCase();
}

export function validateAdminUsername(raw: string): string | null {
  const normalized = normalizeAdminUsername(raw);
  if (normalized === '') {
    return 'Enter a username.';
  }
  if (!ADMIN_USERNAME_PATTERN.test(normalized)) {
    return 'Use 2–64 lowercase letters, digits, ".", "_", or "-", starting with a letter or digit.';
  }
  return null;
}

export function validateCurrentPassword(value: string): string | null {
  if (value === '') {
    return 'Enter your current password.';
  }
  if (codePointLength(value) > CURRENT_PASSWORD_MAX_LENGTH) {
    return `Current password must be at most ${CURRENT_PASSWORD_MAX_LENGTH} characters.`;
  }
  return null;
}

export function validateNewPassword(value: string): string | null {
  if (value === '' || value.trim() === '') {
    return 'Password cannot be blank.';
  }
  const length = codePointLength(value);
  if (length < PASSWORD_MIN_LENGTH || length > PASSWORD_MAX_LENGTH) {
    return `Password must be ${PASSWORD_MIN_LENGTH}–${PASSWORD_MAX_LENGTH} characters.`;
  }
  return null;
}

function secureRandomIndex(maxExclusive: number): number {
  if (maxExclusive <= 1) return 0;
  const maxUnbiased = Math.floor(0x1_00_00_00_00 / maxExclusive) * maxExclusive;
  const buffer = new Uint32Array(1);
  while (true) {
    globalThis.crypto.getRandomValues(buffer);
    const candidate = buffer[0] ?? 0;
    if (candidate < maxUnbiased) {
      return candidate % maxExclusive;
    }
  }
}

function pickRandomChar(alphabet: string): string {
  const index = secureRandomIndex(alphabet.length);
  return alphabet[index] ?? alphabet[0] ?? 'A';
}

/**
 * Generate a cryptographically strong password using `crypto.getRandomValues`
 * with unbiased rejection sampling and at least one character from each class.
 */
export function generateStrongPassword(length = 20): string {
  const boundedLength = Math.min(
    PASSWORD_MAX_LENGTH,
    Math.max(PASSWORD_MIN_LENGTH, Math.floor(length)),
  );
  const chars: string[] = [
    pickRandomChar(UPPER_CHARS),
    pickRandomChar(LOWER_CHARS),
    pickRandomChar(DIGIT_CHARS),
    pickRandomChar(SYMBOL_CHARS),
  ];
  while (chars.length < boundedLength) {
    chars.push(pickRandomChar(ALL_PASSWORD_CHARS));
  }
  for (let i = chars.length - 1; i > 0; i -= 1) {
    const j = secureRandomIndex(i + 1);
    const tmp = chars[i];
    const swap = chars[j];
    if (tmp !== undefined && swap !== undefined) {
      chars[i] = swap;
      chars[j] = tmp;
    }
  }
  return chars.join('');
}

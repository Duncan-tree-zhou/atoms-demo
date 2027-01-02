import { codePointLength } from './password-utils';

export const INVITE_REQUEST_NAME_MAX_LENGTH = 80;
export const INVITE_REQUEST_EMAIL_MAX_LENGTH = 254;
export const INVITE_REQUEST_EMAIL_LOCAL_MAX_LENGTH = 64;
export const INVITE_REQUEST_REASON_MAX_LENGTH = 500;
export const INVITE_REQUEST_ADMIN_NOTE_MAX_LENGTH = 300;

/**
 * Canonical ASCII email regex matching backend `notification_settings.EMAIL_PATTERN`
 * frozen in `docs/API_CONTRACT.md`.
 */
export const INVITE_REQUEST_EMAIL_PATTERN =
  /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;

export function hasAsciiControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code !== undefined && (code < 0x20 || code === 0x7f)) return true;
  }
  return false;
}

export function hasDisallowedReasonControlChars(value: string): boolean {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code === undefined) continue;
    if (code === 0x7f) return true;
    if (code < 0x20 && ch !== '\n' && ch !== '\t') return true;
  }
  return false;
}

export function normalizeInviteRequestEmail(raw: string): string {
  return raw.trim().toLowerCase();
}

export function normalizeInviteRequestReason(raw: string): string {
  return raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n').trim();
}

export function isValidInviteRequestName(raw: string): boolean {
  const trimmed = raw.trim();
  const len = codePointLength(trimmed);
  if (len < 1 || len > INVITE_REQUEST_NAME_MAX_LENGTH) return false;
  return !hasAsciiControlChars(trimmed);
}

export function isValidInviteRequestEmail(raw: string): boolean {
  const normalized = normalizeInviteRequestEmail(raw);
  if (
    normalized === '' ||
    normalized.length > INVITE_REQUEST_EMAIL_MAX_LENGTH ||
    hasAsciiControlChars(normalized)
  ) {
    return false;
  }
  const atIndex = normalized.indexOf('@');
  if (atIndex <= 0 || atIndex > INVITE_REQUEST_EMAIL_LOCAL_MAX_LENGTH) {
    return false;
  }
  return INVITE_REQUEST_EMAIL_PATTERN.test(normalized);
}

export function isValidInviteRequestReason(raw: string): boolean {
  const normalized = normalizeInviteRequestReason(raw);
  const len = codePointLength(normalized);
  if (len < 1 || len > INVITE_REQUEST_REASON_MAX_LENGTH) return false;
  return !hasDisallowedReasonControlChars(normalized);
}

export const TECHNICAL_DETAILS_STORAGE_KEY =
  'atoms.console.show-technical-details';

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;

function resolveStorage(storage?: StorageLike | null): StorageLike | null {
  if (storage !== undefined) return storage;
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

/**
 * Reads the global Technical details switch preference. Only the exact values
 * written by the console ("true"/"false") are honored; a missing, invalid,
 * corrupt, or unreadable value falls back to the default (off).
 */
export function readTechnicalDetailsPreference(
  storage?: StorageLike | null,
): boolean {
  try {
    const target = resolveStorage(storage);
    if (!target) return false;
    return target.getItem(TECHNICAL_DETAILS_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

/** Persists the global Technical details switch preference. */
export function writeTechnicalDetailsPreference(
  show: boolean,
  storage?: StorageLike | null,
): void {
  try {
    const target = resolveStorage(storage);
    if (!target) return;
    target.setItem(TECHNICAL_DETAILS_STORAGE_KEY, show ? 'true' : 'false');
  } catch {
    // Storage may be unavailable or read-only (private mode/quota); the
    // in-memory switch state still works for the current page session.
  }
}

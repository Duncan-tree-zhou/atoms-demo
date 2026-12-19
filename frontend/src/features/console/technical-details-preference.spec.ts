import {
  readTechnicalDetailsPreference,
  TECHNICAL_DETAILS_STORAGE_KEY,
  writeTechnicalDetailsPreference,
} from './technical-details-preference';

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
    data,
  };
}

describe('Technical details preference storage', () => {
  test('Should default off when no preference has been saved', () => {
    expect(readTechnicalDetailsPreference()).toBe(false);
    expect(readTechnicalDetailsPreference(memoryStorage())).toBe(false);
    expect(readTechnicalDetailsPreference(null)).toBe(false);
    expect(TECHNICAL_DETAILS_STORAGE_KEY).toMatch(/^atoms\.console\./);
  });

  test('Should persist and read only the exact true/false values', () => {
    const storage = memoryStorage();
    writeTechnicalDetailsPreference(true, storage);
    expect(storage.data.get(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
    expect(readTechnicalDetailsPreference(storage)).toBe(true);

    writeTechnicalDetailsPreference(false, storage);
    expect(storage.data.get(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('false');
    expect(readTechnicalDetailsPreference(storage)).toBe(false);

    writeTechnicalDetailsPreference(true);
    expect(localStorage.getItem(TECHNICAL_DETAILS_STORAGE_KEY)).toBe('true');
    expect(readTechnicalDetailsPreference()).toBe(true);
    expect(localStorage.length).toBe(1);
  });

  test('Should fall back off for invalid or corrupt stored values', () => {
    for (const value of ['1', '0', 'yes', 'TRUE', '', '{}', 'null', 'true ']) {
      localStorage.setItem(TECHNICAL_DETAILS_STORAGE_KEY, value);
      expect(readTechnicalDetailsPreference()).toBe(false);
    }
  });

  test('Should handle storage access errors safely', () => {
    const throwing = {
      getItem: () => {
        throw new Error('denied');
      },
      setItem: () => {
        throw new Error('denied');
      },
    };
    expect(readTechnicalDetailsPreference(throwing)).toBe(false);
    expect(() => writeTechnicalDetailsPreference(true, throwing)).not.toThrow();
  });
});

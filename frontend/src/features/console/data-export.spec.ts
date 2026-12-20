import {
  buildDataExportCsvPath,
  exportCsvFallbackFilename,
  exportCsvShortSessionId,
  parseContentDispositionFilename,
  resolveExportCsvFilename,
  sanitizeCsvFilename,
} from './data-export';

const SESSION_ID = '11111111-1111-4111-8111-111111111111';

describe('CSV export path and filename helpers', () => {
  test('Should build export paths with encoded session ids and optional collection query', () => {
    expect(buildDataExportCsvPath(SESSION_ID, null)).toBe(
      `/sessions/${SESSION_ID}/data/export.csv`,
    );
    expect(buildDataExportCsvPath('s/1', undefined)).toBe(
      '/sessions/s%2F1/data/export.csv',
    );
    expect(buildDataExportCsvPath(SESSION_ID, 'submissions')).toBe(
      `/sessions/${SESSION_ID}/data/export.csv?collection=submissions`,
    );
    expect(buildDataExportCsvPath(SESSION_ID, 'a&b')).toBe(
      `/sessions/${SESSION_ID}/data/export.csv?collection=a%26b`,
    );
  });

  test('Should derive the contract fallback filename from the first 8 session hex characters', () => {
    expect(exportCsvShortSessionId(SESSION_ID)).toBe('11111111');
    expect(
      exportCsvShortSessionId('ABCDEF01-1111-4111-8111-111111111111'),
    ).toBe('abcdef01');
    expect(exportCsvShortSessionId('s/1')).toBe('s1');
    expect(exportCsvShortSessionId('///')).toBe('session');
    expect(exportCsvFallbackFilename(SESSION_ID, null)).toBe(
      'aether-11111111-all.csv',
    );
    expect(exportCsvFallbackFilename(SESSION_ID, 'contact')).toBe(
      'aether-11111111-contact.csv',
    );
    expect(exportCsvFallbackFilename(SESSION_ID, 'Bad Slug')).toBe(
      'aether-11111111-all.csv',
    );
  });

  test('Should parse Content-Disposition filenames robustly', () => {
    expect(
      parseContentDispositionFilename(
        'attachment; filename="aether-11111111-submissions.csv"',
      ),
    ).toBe('aether-11111111-submissions.csv');
    expect(
      parseContentDispositionFilename('ATTACHMENT; FILENAME="Report.CSV"'),
    ).toBe('Report.CSV');
    expect(
      parseContentDispositionFilename(
        "attachment; filename*=UTF-8''aether%2D11111111%2Dall.csv",
      ),
    ).toBe('aether-11111111-all.csv');
    expect(
      parseContentDispositionFilename(
        'attachment; filename="plain.csv"; filename*=UTF-8\'\'preferred%20file.csv',
      ),
    ).toBe('preferred file.csv');
    expect(
      parseContentDispositionFilename(
        'attachment; filename="semi;colon.csv"; size=12',
      ),
    ).toBe('semi;colon.csv');
    expect(
      parseContentDispositionFilename(
        'attachment; filename="escaped\\"quote.csv"',
      ),
    ).toBe('escaped"quote.csv');
    expect(
      parseContentDispositionFilename('attachment; filename=unquoted.csv'),
    ).toBe('unquoted.csv');
    expect(parseContentDispositionFilename('inline')).toBeNull();
    expect(parseContentDispositionFilename('')).toBeNull();
    expect(parseContentDispositionFilename(null)).toBeNull();
    expect(
      parseContentDispositionFilename(
        "attachment; filename*=UTF-8''bad%ZZ.csv",
      ),
    ).toBe('bad%ZZ.csv');
  });

  test('Should sanitize unsafe filenames and fall back to the contract name', () => {
    const fallback = 'aether-11111111-all.csv';
    expect(sanitizeCsvFilename('good-name.csv', fallback)).toBe(
      'good-name.csv',
    );
    expect(sanitizeCsvFilename('Report.CSV', fallback)).toBe('Report.csv');
    expect(sanitizeCsvFilename('no-extension', fallback)).toBe(
      'no-extension.csv',
    );
    const traversal = sanitizeCsvFilename('../../etc/passwd', fallback);
    expect(traversal).toBe('etc-passwd.csv');
    expect(traversal).not.toContain('/');
    expect(traversal).not.toContain('..');
    expect(sanitizeCsvFilename('..\\..\\windows\\evil.csv', fallback)).toBe(
      'windows-evil.csv',
    );
    expect(sanitizeCsvFilename('bad\u0000\nname.csv', fallback)).toBe(
      'badname.csv',
    );
    const unsafe = sanitizeCsvFilename('a<b>c?.csv', fallback);
    expect(unsafe).toBe('a-b-c.csv');
    expect(unsafe).not.toMatch(/[<>?]/);
    expect(sanitizeCsvFilename('', fallback)).toBe(fallback);
    expect(sanitizeCsvFilename(null, fallback)).toBe(fallback);
    expect(sanitizeCsvFilename('..', fallback)).toBe(fallback);
    expect(sanitizeCsvFilename('...', fallback)).toBe(fallback);
    expect(sanitizeCsvFilename('a/b/', fallback)).toBe('a-b.csv');
    const long = sanitizeCsvFilename(`${'x'.repeat(200)}.csv`, fallback);
    expect(long.length).toBeLessThanOrEqual(120);
    expect(long.endsWith('.csv')).toBe(true);
  });

  test('Should fall back for non-ASCII stems, bidi controls and reserved device names', () => {
    const fallback = 'aether-11111111-all.csv';
    expect(sanitizeCsvFilename('报告.csv', fallback)).toBe(fallback);
    expect(sanitizeCsvFilename('数据-报告.csv', fallback)).toBe(fallback);
    expect(sanitizeCsvFilename('report-报告.csv', fallback)).toBe('report.csv');
    expect(sanitizeCsvFilename('\u202Ereport.csv', fallback)).toBe(
      'report.csv',
    );
    expect(sanitizeCsvFilename('report\u202E.csv', fallback)).toBe(
      'report.csv',
    );
    expect(sanitizeCsvFilename('\u202E.csv', fallback)).toBe(fallback);
    expect(sanitizeCsvFilename('report\u2066fdp\u2069.csv', fallback)).toBe(
      'reportfdp.csv',
    );
    for (const reserved of [
      'CON.csv',
      'con.csv',
      'PRN.csv',
      'AUX.csv',
      'NUL.csv',
      'COM1.csv',
      'LPT9.csv',
      'CON.report.csv',
    ]) {
      expect(sanitizeCsvFilename(reserved, fallback)).toBe(fallback);
    }
  });

  test('Should resolve header filenames with fallback for missing or unsafe values', () => {
    expect(
      resolveExportCsvFilename(
        'attachment; filename="custom.csv"',
        SESSION_ID,
        'contact',
      ),
    ).toBe('custom.csv');
    expect(resolveExportCsvFilename(null, SESSION_ID, 'contact')).toBe(
      'aether-11111111-contact.csv',
    );
    expect(resolveExportCsvFilename('', SESSION_ID, null)).toBe(
      'aether-11111111-all.csv',
    );
    expect(
      resolveExportCsvFilename(
        'attachment; filename="../../evil.sh"',
        SESSION_ID,
        null,
      ),
    ).toBe('evil.sh.csv');
    expect(
      resolveExportCsvFilename(
        'attachment; filename="???"',
        SESSION_ID,
        'contact',
      ),
    ).toBe('aether-11111111-contact.csv');
    expect(
      resolveExportCsvFilename(
        'attachment; filename="报告.csv"',
        SESSION_ID,
        'contact',
      ),
    ).toBe('aether-11111111-contact.csv');
    expect(
      resolveExportCsvFilename(
        "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.csv",
        SESSION_ID,
        null,
      ),
    ).toBe('aether-11111111-all.csv');
  });
});

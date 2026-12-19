import {
  ConsoleApiError,
  describeConsoleError,
  errorFromEnvelope,
  extractErrorEnvelope,
  isAbortError,
  isSessionNotFoundError,
  messageForErrorCode,
  messageForWsError,
  networkError,
} from './errors';

describe('Console error messages', () => {
  test('Should map the contract REST error codes to clear messages', () => {
    expect(messageForErrorCode('turn_in_progress')).toMatch(
      /turn is already in progress/i,
    );
    expect(messageForErrorCode('publish_in_progress')).toMatch(
      /already publishing/i,
    );
    expect(messageForErrorCode('publish_busy')).toMatch(
      /another session is publishing/i,
    );
    expect(messageForErrorCode('publish_busy')).toMatch(/retry/i);
    expect(messageForErrorCode('session_not_found')).toMatch(
      /no longer exists/i,
    );
    expect(messageForErrorCode('session_deleting')).toMatch(/in deletion/i);
    expect(messageForErrorCode('delete_in_progress')).toMatch(
      /already running/i,
    );
    expect(messageForErrorCode('cleanup_required')).toMatch(
      /cleanup has not completed/i,
    );
    expect(messageForErrorCode('cleanup_already_complete')).toMatch(
      /cleanup is already complete/i,
    );
    expect(messageForErrorCode('cleanup_already_complete')).toMatch(
      /Final cleanup \/ Delete session/i,
    );
    expect(messageForErrorCode('invalid_request')).toMatch(/not valid/i);
    expect(messageForErrorCode('internal_error')).toMatch(/unexpected error/i);
    expect(messageForErrorCode('network_error')).toMatch(/could not reach/i);
    expect(messageForErrorCode('plan_pending')).toMatch(
      /approve the plan first/i,
    );
    expect(messageForErrorCode('plan_not_pending')).toMatch(
      /no longer awaiting approval/i,
    );
    expect(messageForErrorCode('plan_not_found')).toMatch(
      /could not be found/i,
    );
  });

  test('Should fall back to the server message for unknown codes', () => {
    expect(messageForErrorCode('mystery', 'Server said no.')).toBe(
      'Server said no.',
    );
    expect(messageForErrorCode(null, '  ')).toBe(
      'Something went wrong. Please try again.',
    );
  });

  test('Should read the error envelope safely', () => {
    expect(
      extractErrorEnvelope({
        error: { code: 'publish_busy', message: 'Busy' },
      }),
    ).toEqual({ code: 'publish_busy', message: 'Busy' });
    expect(extractErrorEnvelope(null)).toEqual({ code: null, message: null });
    expect(extractErrorEnvelope({ error: 'nope' })).toEqual({
      code: null,
      message: null,
    });
    expect(extractErrorEnvelope({ error: { code: 1 } })).toEqual({
      code: null,
      message: null,
    });
  });

  test('Should build an API error from an envelope', () => {
    const error = errorFromEnvelope(
      { error: { code: 'publish_busy', message: 'Another build is running' } },
      409,
    );
    expect(error).toBeInstanceOf(ConsoleApiError);
    expect(error.code).toBe('publish_busy');
    expect(error.status).toBe(409);
    expect(error.serverMessage).toBe('Another build is running');
    expect(error.message).toMatch(/another session is publishing/i);

    const unknown = errorFromEnvelope(
      { error: { code: 'custom', message: 'Custom detail' } },
      400,
    );
    expect(unknown.code).toBe('custom');
    expect(unknown.message).toBe('Custom detail');

    const missing = errorFromEnvelope('not json', 500);
    expect(missing.code).toBe('internal_error');
    expect(missing.status).toBe(500);
  });

  test('Should create a network error and describe errors', () => {
    const error = networkError();
    expect(error.code).toBe('network_error');
    expect(error.status).toBe(0);
    expect(error.message).toMatch(/could not reach/i);

    expect(describeConsoleError(error)).toBe(error.message);
    expect(describeConsoleError(new Error('boom'))).toBe(
      'Something went wrong. Please try again.',
    );
    expect(describeConsoleError(null)).toBe(
      'Something went wrong. Please try again.',
    );
  });

  test('Should detect session_not_found and abort errors', () => {
    expect(
      isSessionNotFoundError(
        new ConsoleApiError('session_not_found', 'gone', 404),
      ),
    ).toBe(true);
    expect(isSessionNotFoundError(errorFromEnvelope({}, 500))).toBe(false);
    expect(isSessionNotFoundError(new Error('gone'))).toBe(false);

    const abort = new DOMException('Aborted', 'AbortError');
    expect(isAbortError(abort)).toBe(true);
    expect(isAbortError({ name: 'AbortError' })).toBe(true);
    expect(isAbortError(new Error('nope'))).toBe(false);
  });

  test('Should prefer the WebSocket error message and fall back to the code map', () => {
    expect(
      messageForWsError({ code: 'invalid_request', message: 'Empty text' }),
    ).toBe('Empty text');
    expect(messageForWsError({ code: 'invalid_request', message: '  ' })).toBe(
      messageForErrorCode('invalid_request'),
    );
    expect(
      messageForWsError({ code: 'turn_in_progress', message: '' }),
    ).toMatch(/turn is already in progress/i);
  });
});

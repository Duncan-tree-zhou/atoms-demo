import {
  ConsoleApiError,
  describeConsoleError,
  describeMediaError,
  errorFromEnvelope,
  extractErrorEnvelope,
  isAbortError,
  isSessionLimitReachedError,
  isSessionNotFoundError,
  isSessionTokenLimitReachedError,
  isUnauthorizedError,
  messageForErrorCode,
  messageForWsError,
  networkError,
  SESSION_TOKEN_LIMIT_REACHED_CODE,
  SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
  sessionLimitReachedMessage,
  sessionLimitReachedMessageForError,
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
    expect(messageForErrorCode('session_limit_reached')).toBe(
      'Session limit reached (10). Delete a session before creating a new one.',
    );
  });

  test('Should build session limit guidance from the server message or current limit', () => {
    const serverMessage =
      'Session limit reached (10). Delete a session before creating a new one.';
    const limitError = errorFromEnvelope(
      {
        error: { code: 'session_limit_reached', message: serverMessage },
      },
      409,
    );
    expect(sessionLimitReachedMessage(3)).toBe(
      'Session limit reached (3). Delete a session before creating a new one.',
    );
    expect(
      sessionLimitReachedMessageForError(
        new ConsoleApiError(
          'session_limit_reached',
          serverMessage,
          409,
          'Session limit reached (3). Delete a session before creating a new one.',
        ),
        10,
      ),
    ).toBe(
      'Session limit reached (3). Delete a session before creating a new one.',
    );
    expect(sessionLimitReachedMessageForError(limitError, 3)).toBe(
      serverMessage,
    );
    expect(
      sessionLimitReachedMessageForError(
        new ConsoleApiError('session_limit_reached', 'detail', 409, 'Nope'),
        3,
      ),
    ).toBe(
      'Session limit reached (3). Delete a session before creating a new one.',
    );
    expect(
      sessionLimitReachedMessageForError(
        new ConsoleApiError('session_limit_reached', 'detail', 409, null),
        7,
      ),
    ).toBe(
      'Session limit reached (7). Delete a session before creating a new one.',
    );
    expect(isSessionLimitReachedError(limitError)).toBe(true);
    expect(isSessionLimitReachedError(new Error('limit'))).toBe(false);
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

describe('Session token limit errors', () => {
  test('Should preserve the server token-limit message verbatim for this code', () => {
    expect(SESSION_TOKEN_LIMIT_REACHED_CODE).toBe(
      'session_token_limit_reached',
    );
    expect(SESSION_TOKEN_LIMIT_REACHED_MESSAGE).toBe(
      'This session has reached its 100M token limit. Start a new session to continue.',
    );
    const serverMessage = 'Custom token cap message from backend.';
    const error = errorFromEnvelope(
      {
        error: {
          code: 'session_token_limit_reached',
          message: serverMessage,
        },
      },
      409,
    );
    expect(error).toMatchObject({
      code: 'session_token_limit_reached',
      status: 409,
      message: serverMessage,
      serverMessage,
    });
    expect(isSessionTokenLimitReachedError(error)).toBe(true);
    expect(
      isSessionTokenLimitReachedError(new ConsoleApiError('other', 'x', 409)),
    ).toBe(false);
    expect(isSessionTokenLimitReachedError(new Error('x'))).toBe(false);
    expect(
      messageForErrorCode('session_token_limit_reached', serverMessage),
    ).toBe(serverMessage);
    expect(messageForErrorCode('session_token_limit_reached', '   ')).toBe(
      SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
    );
    expect(messageForErrorCode('session_token_limit_reached')).toBe(
      SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
    );
    expect(messageForErrorCode('session_token_limit_reached', null)).toBe(
      SESSION_TOKEN_LIMIT_REACHED_MESSAGE,
    );
  });

  test('Should prefer the WS token-limit message and fall back to the exact contract copy', () => {
    const serverMessage = 'Backend cap reached.';
    expect(
      messageForWsError({
        code: 'session_token_limit_reached',
        message: serverMessage,
      }),
    ).toBe(serverMessage);
    expect(
      messageForWsError({
        code: 'session_token_limit_reached',
        message: '   ',
      }),
    ).toBe(SESSION_TOKEN_LIMIT_REACHED_MESSAGE);
    expect(
      messageForWsError({
        code: 'session_token_limit_reached',
        message: '',
      }),
    ).toBe(SESSION_TOKEN_LIMIT_REACHED_MESSAGE);
  });
});

describe('Media asset error messages', () => {
  test('Should map contract media error codes and surface server details cleanly', () => {
    expect(messageForErrorCode('asset_not_found')).toMatch(/not be found/i);
    expect(messageForErrorCode('upload_not_found')).toMatch(
      /expired|cancelled/i,
    );
    expect(messageForErrorCode('asset_quota_exceeded')).toMatch(/300 MiB/i);
    expect(messageForErrorCode('asset_not_ready')).toMatch(/not ready/i);
    expect(messageForErrorCode('upload_incomplete')).toMatch(/incomplete/i);
    expect(messageForErrorCode('unsupported_media_type')).toMatch(
      /SVG is not supported/i,
    );
    expect(messageForErrorCode('media_validation_failed')).toMatch(/40 MP/i);
    expect(messageForErrorCode('insufficient_storage')).toMatch(
      /temporarily full/i,
    );
    expect(messageForErrorCode('rate_limited')).toMatch(/too many requests/i);
    expect(messageForErrorCode('range_not_satisfiable')).toMatch(/range/i);

    const quotaErr = errorFromEnvelope(
      {
        error: {
          code: 'asset_quota_exceeded',
          message: 'Quota exceeded: 300 MiB limit reached.',
        },
      },
      409,
    );
    expect(describeMediaError(quotaErr)).toBe(
      'Quota exceeded: 300 MiB limit reached.',
    );

    const payloadErr = new ConsoleApiError(
      'payload_too_large',
      'generic',
      413,
      null,
    );
    expect(describeMediaError(payloadErr)).toMatch(/15 MiB/);
  });
});

describe('Phase 2 auth & admin user lifecycle error mapping', () => {
  test('Should exclude invalid_current_password from isUnauthorizedError and map Phase 2 codes', () => {
    expect(
      isUnauthorizedError(
        new ConsoleApiError(
          'invalid_current_password',
          'Current password is incorrect.',
          401,
        ),
      ),
    ).toBe(false);
    expect(
      isUnauthorizedError(
        new ConsoleApiError(
          'not_authenticated',
          'Authentication required.',
          401,
        ),
      ),
    ).toBe(true);
    expect(messageForErrorCode('invalid_current_password')).toBe(
      'Current password is incorrect.',
    );
    expect(messageForErrorCode('password_unchanged')).toMatch(/different/i);
    expect(messageForErrorCode('username_already_exists')).toMatch(
      /already exists/i,
    );
    expect(messageForErrorCode('cannot_demote_self')).toMatch(
      /cannot demote your own/i,
    );
    expect(messageForErrorCode('cannot_demote_last_admin')).toMatch(
      /last active admin/i,
    );
    expect(messageForErrorCode('cannot_reset_own_password')).toMatch(
      /Change Password/i,
    );
    expect(messageForErrorCode('cannot_revoke_self')).toMatch(/Sign out/i);
    expect(messageForErrorCode('cannot_delete_self')).toMatch(
      /cannot delete your own/i,
    );
    expect(messageForErrorCode('cannot_delete_last_admin')).toMatch(
      /last active admin/i,
    );
    expect(messageForErrorCode('user_has_sessions')).toMatch(
      /Delete their sessions first/i,
    );
  });
});

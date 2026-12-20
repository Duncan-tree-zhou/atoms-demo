import { ConsoleApiError } from '@/features/console/errors';
import { mapRouteSaveError } from './useRouteConfig';

describe('Route save error mapping', () => {
  test('Should map 409 route_name_conflict to the exact contract message', () => {
    expect(
      mapRouteSaveError(
        new ConsoleApiError(
          'route_name_conflict',
          'Server conflict message',
          409,
          'Server conflict message',
        ),
      ),
    ).toEqual({
      code: 'route_name_conflict',
      message: 'Route name is already in use.',
    });
  });

  test('Should show the server field message for 400 invalid_request with a fallback', () => {
    expect(
      mapRouteSaveError(
        new ConsoleApiError(
          'invalid_request',
          'generic',
          400,
          'Route name "x" is invalid.',
        ),
      ),
    ).toEqual({
      code: 'invalid_request',
      message: 'Route name "x" is invalid.',
    });
    expect(
      mapRouteSaveError(
        new ConsoleApiError(
          'invalid_request',
          'max_routes',
          400,
          'At most 1 custom route name is allowed.',
        ),
      ),
    ).toEqual({
      code: 'invalid_request',
      message: 'At most 1 custom route name is allowed.',
    });
    expect(
      mapRouteSaveError(new ConsoleApiError('invalid_request', 'generic', 400)),
    ).toEqual({
      code: 'invalid_request',
      message:
        'The route name was rejected as invalid. Check the route name and try again.',
    });
    expect(
      mapRouteSaveError(new ConsoleApiError('other', 'generic', 400, '  ')),
    ).toEqual({
      code: 'invalid_request',
      message:
        'The route name was rejected as invalid. Check the route name and try again.',
    });
  });

  test('Should map 404, 409 deleting, network and unknown errors', () => {
    expect(
      mapRouteSaveError(new ConsoleApiError('session_not_found', 'm', 404)),
    ).toEqual({
      code: 'session_not_found',
      message: 'This session is no longer available.',
    });
    expect(
      mapRouteSaveError(
        new ConsoleApiError('session_deleting', 'm', 409, 'deletion'),
      ),
    ).toEqual({
      code: 'session_deleting',
      message:
        'This session is in deletion. Route names cannot be changed until cleanup finishes or is finalized.',
    });
    expect(
      mapRouteSaveError(new ConsoleApiError('network_error', 'm', 0)),
    ).toEqual({
      code: 'network_error',
      message:
        'Could not reach the Aether server. Check your connection and try again. Your edits are still here.',
    });
    expect(
      mapRouteSaveError(new ConsoleApiError('internal_error', 'm', 500)),
    ).toEqual({
      code: 'internal_error',
      message: 'Something went wrong while saving. Please try again.',
    });
    expect(mapRouteSaveError(new Error('unexpected'))).toEqual({
      code: null,
      message: 'Something went wrong while saving. Please try again.',
    });
  });
});

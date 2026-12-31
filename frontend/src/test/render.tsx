import { act, type RenderOptions, render } from '@testing-library/react';
import type { ReactElement } from 'react';
import {
  createMemoryRouter,
  type RouteObject,
  RouterProvider,
} from 'react-router';
import { AuthProvider, type AuthState } from '@/features/auth/AuthProvider';
import { MOCK_ADMIN_USER, MOCK_FIXTURE_USER } from '@/mocks/handlers';

export type RenderAuthOption =
  'authenticated' | 'admin' | 'unauthenticated' | 'boot' | AuthState;

type RenderOptionsWithRouter = Omit<RenderOptions, 'queries' | 'wrapper'> & {
  // Initial URL of the in-memory router
  route?: string;
  // Auth mode: existing console tests default to an authenticated user fixture
  // without a /me request; admin tests pass 'admin'; auth gate tests pass 'boot'.
  auth?: RenderAuthOption;
};

const AUTHENTICATED_FIXTURE_USER: AuthState = {
  status: 'authenticated',
  user: { ...MOCK_FIXTURE_USER },
  reason: null,
  errorMessage: null,
};

const AUTHENTICATED_ADMIN_USER: AuthState = {
  status: 'authenticated',
  user: { ...MOCK_ADMIN_USER },
  reason: null,
  errorMessage: null,
};

const UNAUTHENTICATED_INITIAL: AuthState = {
  status: 'unauthenticated',
  user: null,
  reason: 'initial',
  errorMessage: null,
};

function initialAuthFor(option: RenderAuthOption): AuthState | undefined {
  if (option === 'boot') return undefined;
  if (option === 'authenticated') return AUTHENTICATED_FIXTURE_USER;
  if (option === 'admin') return AUTHENTICATED_ADMIN_USER;
  if (option === 'unauthenticated') return UNAUTHENTICATED_INITIAL;
  return option;
}

export function renderRoutes(
  createRoutes: () => RouteObject[],
  {
    route = '/',
    auth = 'authenticated',
    ...renderOptions
  }: RenderOptionsWithRouter = {},
) {
  const router = createMemoryRouter(createRoutes(), {
    initialEntries: [route],
  });
  const initialAuth = initialAuthFor(auth);

  const view = render(
    <AuthProvider initialAuth={initialAuth}>
      <RouterProvider router={router} />
    </AuthProvider>,
    renderOptions,
  );

  return { ...view, router };
}

export function renderWithProviders(
  ui: ReactElement,
  options?: RenderOptionsWithRouter,
) {
  return renderRoutes(() => [{ path: '*', element: ui }], options);
}

export async function actAndFlush(callback: () => Promise<unknown>) {
  await act(async () => {
    await callback();
    await new Promise((resolve) => requestAnimationFrame(resolve));
  });
}

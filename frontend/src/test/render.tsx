import { act, type RenderOptions, render } from '@testing-library/react';
import type { ReactElement } from 'react';
import {
  createMemoryRouter,
  type RouteObject,
  RouterProvider,
} from 'react-router';

type RenderOptionsWithRouter = Omit<RenderOptions, 'queries' | 'wrapper'> & {
  // Initial URL of the in-memory router
  route?: string;
};

export function renderRoutes(
  createRoutes: () => RouteObject[],
  { route = '/', ...renderOptions }: RenderOptionsWithRouter = {},
) {
  const router = createMemoryRouter(createRoutes(), {
    initialEntries: [route],
  });

  return render(<RouterProvider router={router} />, renderOptions);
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

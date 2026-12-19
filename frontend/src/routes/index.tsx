import { createBrowserRouter, type RouteObject } from 'react-router';
import { RequireAuth } from '@/features/auth/components/AuthGate';
import { LoginPage } from '@/features/auth/components/LoginPage';
import ConsolePage from '@/features/console/components/ConsolePage';
import { ErrorFallback } from '@/UI/Elements/ErrorFallback';
import NotFoundPage from './NotFound/NotFoundPage';

export function createRoutes(): RouteObject[] {
  return [
    {
      path: '/login',
      Component: LoginPage,
      ErrorBoundary: ErrorFallback,
    },
    {
      path: '/',
      Component: RequireAuth,
      ErrorBoundary: ErrorFallback,
      children: [
        {
          index: true,
          Component: ConsolePage,
        },
        {
          path: '*',
          Component: NotFoundPage,
        },
      ],
    },
  ];
}

export function createAppRouter() {
  return createBrowserRouter(createRoutes());
}

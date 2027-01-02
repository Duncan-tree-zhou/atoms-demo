import { createBrowserRouter, type RouteObject } from 'react-router';
import AdminPage from '@/features/admin/components/AdminPage';
import { RequireAdmin, RequireAuth } from '@/features/auth/components/AuthGate';
import { LoginPage } from '@/features/auth/components/LoginPage';
import { RegisterPage } from '@/features/auth/components/RegisterPage';
import { RequestInvitePage } from '@/features/auth/components/RequestInvitePage';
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
      path: '/admin/login',
      Component: LoginPage,
      ErrorBoundary: ErrorFallback,
    },
    {
      path: '/register',
      Component: RegisterPage,
      ErrorBoundary: ErrorFallback,
    },
    {
      path: '/request-invite',
      Component: RequestInvitePage,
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
          path: 'admin',
          Component: RequireAdmin,
          children: [
            {
              index: true,
              Component: AdminPage,
            },
            {
              path: 'sessions',
              Component: AdminPage,
            },
            {
              path: 'sessions/:sessionId',
              Component: AdminPage,
            },
            {
              path: 'users',
              Component: AdminPage,
            },
            {
              path: 'invites',
              Component: AdminPage,
            },
            {
              path: '*',
              Component: NotFoundPage,
            },
          ],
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

import { createBrowserRouter, type RouteObject } from 'react-router';
import ConsolePage from '@/features/console/components/ConsolePage';
import { ErrorFallback } from '@/UI/Elements/ErrorFallback';
import NotFoundPage from './NotFound/NotFoundPage';

export function createRoutes(): RouteObject[] {
  return [
    {
      path: '/',
      Component: ConsolePage,
      ErrorBoundary: ErrorFallback,
    },
    {
      path: '*',
      Component: NotFoundPage,
      ErrorBoundary: ErrorFallback,
    },
  ];
}

export function createAppRouter() {
  return createBrowserRouter(createRoutes());
}

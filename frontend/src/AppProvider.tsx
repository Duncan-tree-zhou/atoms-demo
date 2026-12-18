import type { ClientOnErrorFunction } from 'react-router';
import { RouterProvider } from 'react-router/dom';
import type { createAppRouter } from '@/routes';

type AppProviderProps = {
  router: ReturnType<typeof createAppRouter>;
};

const reportRouteError: ClientOnErrorFunction = (error) => {
  console.error(error);
};

export function AppProvider({ router }: AppProviderProps) {
  return <RouterProvider onError={reportRouteError} router={router} />;
}

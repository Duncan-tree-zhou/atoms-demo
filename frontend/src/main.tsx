import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createAppRouter } from '@/routes';
import { reloadOnPreloadError } from '@/shared/helpers/preload-error';
import { AppProvider } from './AppProvider';
import { AuthProvider } from './features/auth/AuthProvider';
import '@/UI/Layout/global.css';

window.addEventListener('vite:preloadError', reloadOnPreloadError);

const router = createAppRouter();

const root = document.getElementById('root');
if (!root) throw new Error('Root element not found');

createRoot(root).render(
  <StrictMode>
    <AuthProvider>
      <AppProvider router={router} />
    </AuthProvider>
  </StrictMode>,
);

import { render, screen } from '@testing-library/react';
import { createMemoryRouter } from 'react-router';
import { ErrorFallback } from '@/UI/Elements/ErrorFallback';
import { AppProvider } from './AppProvider';

function Page() {
  return <p>Page</p>;
}

function CrashingPage(): never {
  throw new Error('Render failed');
}

describe('AppProvider', () => {
  test('Should render the configured route', () => {
    const router = createMemoryRouter([
      { path: '/', Component: Page },
      { path: '/missing', Component: Page },
    ]);
    render(<AppProvider router={router} />);
    expect(screen.getByText('Page')).toBeInTheDocument();
  });

  test('Should show the error fallback when a route crashes', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const router = createMemoryRouter([
      {
        path: '/',
        Component: CrashingPage,
        ErrorBoundary: ErrorFallback,
      },
    ]);
    render(<AppProvider router={router} />);
    expect(await screen.findByRole('alert')).toMatchTextContent(
      /something went wrong/i,
    );
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });
});

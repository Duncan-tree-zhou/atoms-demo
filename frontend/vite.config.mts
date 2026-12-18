import babel from '@rolldown/plugin-babel';
import tailwindcss from '@tailwindcss/vite';
import react, { reactCompilerPreset } from '@vitejs/plugin-react';
import { playwright } from '@vitest/browser-playwright';
import type { Logger } from 'babel-plugin-react-compiler';
import { msw } from 'msw/vite';
import { defineConfig } from 'vitest/config';

const compilerLogger: Logger = {
  logEvent(filename, event) {
    if (event.kind !== 'CompileError' && event.kind !== 'PipelineError') return;
    const reason =
      event.kind === 'CompileError' ? event.detail.reason : event.data;
    console.warn(
      `React Compiler skipped ${filename}:${event.fnLoc?.start.line}: ${reason}`,
    );
  },
};

const devApiTarget = process.env.DEV_API_TARGET ?? 'http://127.0.0.1:8000';

// https://vite.dev/config/
export default defineConfig({
  plugins: [
    react(),
    ...(process.env.VITEST
      ? []
      : [
          babel({ presets: [reactCompilerPreset({ logger: compilerLogger })] }),
        ]),
    tailwindcss(),
    { ...msw({ mode: 'worker-only' }), apply: 'serve' },
  ],
  resolve: {
    tsconfigPaths: true,
  },
  // Local development only: the production console calls the same-origin /api
  // behind the reverse proxy. This proxy lets `pnpm dev` talk to the local
  // backend (HTTP + WebSocket upgrade) without CORS.
  server: {
    proxy: {
      '/api': {
        target: devApiTarget,
        changeOrigin: true,
        ws: true,
      },
    },
  },
  build: {
    sourcemap: false,
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            {
              name: 'vendor-react',
              test: /[\\/]node_modules[\\/](react|react-dom|react-router[^\\/]*|react-redux)[\\/]/,
            },
          ],
        },
      },
    },
  },
  test: {
    globals: true,
    restoreMocks: true,
    projects: [
      {
        test: {
          name: 'unit',
          include: ['src/**/*.spec.ts'],
          // Node's own localStorage, kept in memory
          execArgv: ['--localstorage-file=:memory:'],
          setupFiles: ['./src/test/unit.setup.ts'],
        },
      },
      {
        test: {
          name: 'browser',
          include: ['src/**/*.spec.tsx'],
          setupFiles: ['./src/test/browser.setup.ts'],
          browser: {
            enabled: true,
            provider: playwright(),
            headless: true,
            instances: [{ browser: 'chromium' }],
            // Testing Library already prints the DOM of a failed query
            screenshotFailures: false,
          },
        },
      },
    ],
    coverage: {
      reporter: ['text', 'html'],
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        'src/main.tsx',
        'src/**/*.d.ts',
        'src/UI/Base/**',
        'src/UI/Elements/**',
        'src/UI/Layout/global.css',
        'src/mocks/**',
        'src/test/**',
      ],
      // A few points under the current values: fail when coverage drops
      thresholds: {
        statements: 85,
        branches: 70,
        functions: 80,
        lines: 85,
      },
    },
  },
});

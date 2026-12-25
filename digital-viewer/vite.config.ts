import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { resolve } from 'path';
import { readFileSync } from 'node:fs';

// The viewer shows its version in the help dialog: see packages/viewer-core/src/version.ts.
const { version } = JSON.parse(readFileSync(resolve(import.meta.dirname, 'package.json'), 'utf8'));

// When served behind the nginx reverse proxy at /viewer/, set VITE_BASE=/viewer/
// so that Vite serves assets under /viewer/ and rewrites injected paths (e.g.
// /@vite/client → /viewer/@vite/client). In standalone mode, omit the variable.
const base = process.env.VITE_BASE || '/';

export default defineConfig({
  base,
  define: {
    __PELICAN_VERSION__: JSON.stringify(version),
  },
  plugins: [svelte()],
  server: {
    port: 5173,
    open: true,
    allowedHosts: process.env.VITE_ALLOWED_HOSTS?.split(',').map((s) => s.trim()),
    proxy: {
      // Proxy tile server requests to avoid CORS issues in development
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
  build: {
    rolldownOptions: {
      input: {
        main: resolve(import.meta.dirname, 'index.html'),
        orchestrated: resolve(import.meta.dirname, 'orchestrated.html'),
      },
      output: {
        // OpenSeadragon in a file of its own: it changes far less often than
        // the viewer's code, so browsers keep their cached copy across releases.
        codeSplitting: {
          groups: [{ name: 'openseadragon', test: /node_modules[\\/]openseadragon[\\/]/ }],
        },
      },
    },
  },
  resolve: {
    alias: {
      '@pathology/fdp-lib': new URL('./packages/fdp-lib/src/index.ts', import.meta.url).pathname,
      '@pathology/viewer-core': new URL('./packages/viewer-core/src/index.ts', import.meta.url).pathname,
      '@pathology/annotations': new URL('./packages/annotations/src/index.ts', import.meta.url).pathname,
      '@pathology/review-state': new URL('./packages/review-state/src/index.ts', import.meta.url).pathname,
      '@pathology/telemetry': new URL('./packages/telemetry/src/index.ts', import.meta.url).pathname,
      '@pathology/voice': new URL('./packages/voice/src/index.ts', import.meta.url).pathname,
    },
  },
  optimizeDeps: {
    exclude: ['@pathology/fdp-lib', '@pathology/viewer-core', '@pathology/annotations', '@pathology/review-state', '@pathology/telemetry', '@pathology/voice'],
  },
});

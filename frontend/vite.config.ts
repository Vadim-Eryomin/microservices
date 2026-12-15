import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

function businessPath(path: string): string {
  // Mirror the production proxy. Do not expose probes or operator routes.
  const target = path.replace(/^\/(api|auth)(?=\/|$)/, '');
  try {
    const clean = new URL(decodeURIComponent(target), 'http://localhost').pathname.replace(/\/+/g, '/');
    if (/^\/(internal|health|metrics)(\/|$)/.test(clean)) return '/not-found';
  } catch {
    return '/not-found';
  }
  return target;
}

export default defineConfig({
  plugins: [react()],
  build: { assetsInlineLimit: 0 },
  server: {
    proxy: {
      '/api': {
        target: process.env.CFP_PROXY || 'http://127.0.0.1:8000',
        rewrite: businessPath,
      },
      '/auth': {
        target: process.env.AUTH_PROXY || 'http://127.0.0.1:8001',
        rewrite: businessPath,
      },
    },
  },
});

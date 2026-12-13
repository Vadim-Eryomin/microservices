import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: { assetsInlineLimit: 0 },
  server: {
    proxy: {
      '/api': {
        target: process.env.CFP_PROXY || 'http://127.0.0.1:8000',
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
      '/auth': {
        target: process.env.AUTH_PROXY || 'http://127.0.0.1:8001',
        rewrite: (path) => path.replace(/^\/auth/, ''),
      },
    },
  },
});

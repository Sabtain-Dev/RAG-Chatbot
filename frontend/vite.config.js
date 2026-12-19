// Vite configuration for the standalone LumeLuxe Assistant React frontend.
//
// Development networking:
//   - `npm run dev`      binds http://localhost:5173 (the CORS-allowlisted origin).
//   - `npm run dev:lan`  binds 0.0.0.0:5173 so phones on the same Wi-Fi can open
//     http://<computer-lan-ip>:5173/.
//   - Both proxy same-origin `/api/*` to the local FastAPI backend. The browser
//     therefore always calls the origin it loaded the app from, on desktop and
//     on phones, without hardcoding a LAN IP and without adding LAN origins to
//     the backend CORS allowlist.
//   - `CHAT_API_PROXY_TARGET` (Node-side only, never exposed to the browser)
//     overrides the proxy target; default http://127.0.0.1:8000.
//
// Port 5173 remains strict. No backend files, production CORS settings or
// production environment configuration are changed by this project.
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export const API_PROXY_TARGET = (
  process.env.CHAT_API_PROXY_TARGET || 'http://127.0.0.1:8000'
).replace(/\/+$/, '');

export const apiProxy = {
  '/api': {
    target: API_PROXY_TARGET,
    changeOrigin: false,
    rewrite: (path) => path.replace(/^\/api(?=\/|$)/, ''),
    configure(proxy) {
      proxy.on('proxyReq', (proxyReq) => {
        // The backend does not compress. Asking for identity encoding keeps
        // proxied JSON and SSE (`/api/chat/stream`) unbuffered end to end.
        proxyReq.setHeader('accept-encoding', 'identity');
      });
    },
  },
};

export default defineConfig({
  plugins: [react()],
  server: {
    host: 'localhost',
    port: 5173,
    strictPort: true,
    proxy: apiProxy,
  },
  preview: {
    host: 'localhost',
    port: 5173,
    strictPort: true,
    proxy: apiProxy,
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.js',
    css: true,
    include: ['src/**/*.test.{js,jsx}', 'tests/**/*.test.{js,jsx}'],
    restoreMocks: true,
  },
});

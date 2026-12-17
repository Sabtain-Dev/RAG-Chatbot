// Vite configuration for the standalone LumeLuxe Assistant React frontend.
// Port 5173 is the only local origin allowed by the existing backend CORS allowlist.
// No backend files or backend configuration are changed by this project.
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    host: 'localhost',
    port: 5173,
    strictPort: true,
  },
  preview: {
    host: 'localhost',
    port: 5173,
    strictPort: true,
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.js',
    css: true,
    include: ['src/**/*.test.{js,jsx}', 'tests/**/*.test.{js,jsx}'],
    restoreMocks: true,
  },
});

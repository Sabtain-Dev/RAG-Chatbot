import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import viteConfig, { API_PROXY_TARGET, apiProxy } from '../vite.config.js';

describe('Vite development proxy configuration', () => {
  it('proxies /api to the loopback backend and strips the prefix', () => {
    const configured = (process.env.CHAT_API_PROXY_TARGET || 'http://127.0.0.1:8000').replace(/\/+$/, '');
    expect(API_PROXY_TARGET).toBe(configured);
    expect(apiProxy['/api'].target).toBe(API_PROXY_TARGET);
    expect(apiProxy['/api'].changeOrigin).toBe(false);
    expect(apiProxy['/api'].rewrite('/api/health')).toBe('/health');
    expect(apiProxy['/api'].rewrite('/api/chat/stream')).toBe('/chat/stream');
    expect(apiProxy['/api'].rewrite('/api/chat/reset')).toBe('/chat/reset');
    expect(apiProxy['/api'].rewrite('/apix/other')).toBe('/apix/other');
  });

  it('mounts the same-origin proxy on dev and preview and keeps port 5173 strict', () => {
    expect(viteConfig.server.proxy).toBe(apiProxy);
    expect(viteConfig.preview.proxy).toBe(apiProxy);
    expect(viteConfig.server.port).toBe(5173);
    expect(viteConfig.preview.port).toBe(5173);
    expect(viteConfig.server.strictPort).toBe(true);
    expect(viteConfig.server.host).toBe('localhost');
  });

  it('hardcodes no development LAN IP in frontend config or API resolution', () => {
    const sources = [
      readFileSync(resolve(process.cwd(), 'src/config/api.js'), 'utf8'),
      readFileSync(resolve(process.cwd(), 'vite.config.js'), 'utf8'),
    ].join('\n');
    expect(sources).not.toMatch(/\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b/);
  });
});

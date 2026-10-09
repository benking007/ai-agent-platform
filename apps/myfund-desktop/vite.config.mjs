import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';

// Web owns business dependencies as well as source. Do not ship a second router,
// chart engine or React version simply because the desktop build uses newer Vite.
const webManifest = JSON.parse(readFileSync(new URL('../myfund-web/package.json', import.meta.url), 'utf8'));
const sharedAliases = Object.keys(webManifest.dependencies).map(name => ({
  find: new RegExp(`^${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?=/|$)`),
  replacement: fileURLToPath(new URL(`../myfund-web/node_modules/${name}`, import.meta.url)),
}));

export default defineConfig({
  root: fileURLToPath(new URL('.', import.meta.url)),
  publicDir: fileURLToPath(new URL('../myfund-web/public', import.meta.url)),
  plugins: [react()],
  base: '/',
  // Source imports outside this app must use one React/router/chart runtime.
  resolve: { alias: sharedAliases },
  build: { outDir: 'dist', emptyOutDir: true },
  server: {
    host: '127.0.0.1',
    // Packaging emits LICENSES.chromium.html; those files must not reload an
    // in-progress dev canvas or discard its unsaved sample input.
    watch: { ignored: ['**/.artifacts/**', '**/dist/**'] },
    proxy: { '/api': { target: 'https://myfund.work', changeOrigin: true } },
  },
});

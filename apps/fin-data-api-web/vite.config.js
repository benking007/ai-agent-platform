import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const target = process.env.API_PLATFORM_PROXY || 'http://127.0.0.1:8020';
const proxy = Object.fromEntries(
  ['/api', '/console-api', '/catalog', '/openapi.json'].map((prefix) => [
    prefix,
    { target, changeOrigin: true },
  ]),
);

export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5176, proxy },
  preview: { host: '127.0.0.1', port: 4176, proxy },
});

import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const apiTarget = env.VITE_API_TARGET || 'http://127.0.0.1:8010';

  return {
    plugins: [react()],
    resolve: { dedupe: ['react', 'react-dom', 'react-router-dom'] },
    server: {
      host: true,
      port: 5174,
      proxy: {
        '/api': {
          target: apiTarget,
          changeOrigin: true,
          secure: apiTarget.startsWith('https:'),
          cookieDomainRewrite: '',
        },
      },
    },
    preview: {
      host: true,
      port: 4174,
    },
  };
});

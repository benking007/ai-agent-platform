import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// dev 环境下将 /api 代理到后端网关（fin-data 等能力由后端统一代理）
export default defineConfig({
  plugins: [react()],
  resolve: { dedupe: ['react', 'react-dom', 'react-router-dom'] },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8010',
        changeOrigin: true,
      },
    },
  },
});

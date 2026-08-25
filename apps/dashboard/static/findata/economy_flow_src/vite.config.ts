import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  // iframe 内嵌于 dashboard（/static/findata/economy_flow/），必须用相对路径
  base: './',
  plugins: [react()],
})

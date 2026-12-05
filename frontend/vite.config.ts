import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      // Backend port: API_PORT=8001 npm run dev (default 8000)
      '/api': { target: `http://127.0.0.1:${process.env.API_PORT ?? '8000'}`, changeOrigin: false },
    },
  },
})

import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// In development the dashboard runs on Vite and forwards API calls to the backend.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
    proxy: { '/api': 'http://127.0.0.1:8010' },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test-setup.ts'],
  },
})

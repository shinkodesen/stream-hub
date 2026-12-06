import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// `npm run dev` serves the UI on :5173 and proxies the API to a running hub on :3000.
// `npm run build` writes the production UI into the Python package, served by FastAPI.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../src/stream_hub/static',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:3000',
      '/ws': { target: 'ws://127.0.0.1:3000', ws: true },
    },
  },
})

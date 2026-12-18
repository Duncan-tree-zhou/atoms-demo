import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Keep base relative so built assets resolve under any subpath,
// such as /p/<session-id>/, instead of the domain root.
export default defineConfig({
  base: './',
  plugins: [react()],
})

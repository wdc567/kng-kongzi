import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import svgr from 'vite-plugin-svgr';
import tailwindcss from '@tailwindcss/vite';

// https://vite.dev/config/
export default defineConfig({
  server: {
    port: 51730,
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
      '@parent': path.resolve(__dirname, '../'),
    },
  },
  base: '/web/',
  plugins: [react(), svgr(), tailwindcss()],
  css: {
    preprocessorOptions: {
      less: {
        relativeUrls: true,
        javascriptEnabled: true
      },
    },
  },
})

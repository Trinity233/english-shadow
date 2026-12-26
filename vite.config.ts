import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 前端开发服务器固定在 127.0.0.1:5173，与 tauri.conf.json 的 devUrl 保持一致。
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2021',
    sourcemap: false,
  },
});

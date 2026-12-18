import { fileURLToPath } from 'node:url';
import { mergeConfig } from 'vite';
import base from './vite.config';

// Reuse the existing dependency-notice plugin and local preview protections.
export default mergeConfig(base, {
  server: { port: 5174, proxy: { '/api': 'http://127.0.0.1:3000' } },
  build: {
    outDir: 'intentide-dist',
    rollupOptions: { input: fileURLToPath(new URL('./intentide.html', import.meta.url)) },
  },
});

import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': process.env.AUCTIONLAB_API ?? 'http://localhost:8000',
      '/ws': { target: process.env.AUCTIONLAB_API ?? 'http://localhost:8000', ws: true },
    },
  },
});

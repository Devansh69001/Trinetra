import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Everything is bundled into dist/ and committed. The judge's machine never
// runs `npm install`, and nothing is fetched from a CDN at runtime -- which is
// what keeps the dashboard working with the network disconnected.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/app/",
  build: { outDir: "dist", emptyOutDir: true, assetsInlineLimit: 0 },
  server: {
    // Dev-only: proxy the API so `npm run dev` talks to the FastAPI process.
    proxy: { "/api": "http://127.0.0.1:8010" },
  },
});

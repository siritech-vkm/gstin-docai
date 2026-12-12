import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: the SPA and the API share one origin (localhost:5173) via the proxy, exactly like
// production behind Caddy. The Host header is kept, so the API's same-origin check passes.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.API_URL ?? "http://localhost:8000" } },
  },
});

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { defineConfig } from "vite";

// Build number shown in the footer: the release version plus the git commit it was built from.
// BUILD_SHA wins (set it in CI or a Docker build without .git); otherwise ask git; otherwise "dev".
function buildSha(): string {
  if (process.env.BUILD_SHA) return process.env.BUILD_SHA.slice(0, 12);
  try {
    return execSync("git rev-parse --short=12 HEAD", { stdio: ["ignore", "pipe", "ignore"] }).toString().trim();
  } catch {
    return "dev";
  }
}
const version = (JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8")) as { version: string })
  .version;

// Dev: the SPA and the API share one origin (localhost:5173) via the proxy, exactly like
// production behind Caddy. The Host header is kept, so the API's same-origin check passes.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  define: {
    __APP_VERSION__: JSON.stringify(version),
    __BUILD_SHA__: JSON.stringify(buildSha()),
  },
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.API_URL ?? "http://localhost:8000" } },
  },
});

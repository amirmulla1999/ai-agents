/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The host name of the address HireFinch is shared at, so a custom domain (Cloudflare named tunnel) is
// accepted too. deploy/home-up.sh sets HIREFINCH_PUBLIC_URL for the web container; elsewhere it is unset.
// (Read through globalThis: this config is type-checked with the browser's types, not Node's.)
function sharedHost(): string[] {
  const env = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env;
  try {
    return env?.HIREFINCH_PUBLIC_URL ? [new URL(env.HIREFINCH_PUBLIC_URL).hostname] : [];
  } catch {
    return [];
  }
}

// The same headers nginx sends (security-headers.inc), for `vite preview`, which serves the public site
// shared from this PC. Plus HSTS: every tunnel serves it over HTTPS.
const SECURITY_HEADERS: Record<string, string> = {
  "Content-Security-Policy":
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-src 'self'; object-src 'none'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "same-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
  "X-Frame-Options": "SAMEORIGIN",
  "Strict-Transport-Security": "max-age=31536000",
};

// In development the SPA runs on :5173 and proxies the API, so the browser still sees one origin.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://localhost:8000",
      "/healthz": "http://localhost:8000",
    },
  },
  // `vite preview` serves the production build; shared from this PC through a Cloudflare named tunnel,
  // Tailscale Funnel or a Cloudflare quick tunnel (docker-compose.home.yml).
  preview: {
    port: 4173,
    proxy: {
      "/api": "http://localhost:8000",
      "/healthz": "http://localhost:8000",
    },
    allowedHosts: [".trycloudflare.com", ".ts.net", ...sharedHost()],
    headers: SECURITY_HEADERS,
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    restoreMocks: true,
  },
});

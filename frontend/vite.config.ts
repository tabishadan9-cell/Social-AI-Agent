import { readFileSync } from "node:fs";
import { fileURLToPath, URL } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const cert = process.env.SOCIALAGENT_HTTPS_CERT;
const key = process.env.SOCIALAGENT_HTTPS_KEY;
const https = cert && key ? { cert: readFileSync(cert), key: readFileSync(key) } : undefined;

const proxy = {
  "/api": {
    target: process.env.VITE_API_TARGET ?? "http://127.0.0.1:8000",
    changeOrigin: false,
    ws: true,
    headers: { "X-Forwarded-Proto": https ? "https" : "http" },
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { https, proxy },
  preview: { https, proxy },
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
});

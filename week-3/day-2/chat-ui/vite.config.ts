import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The browser talks only to Vite, which passes these paths on to the Notes API.
// One origin means no CORS setup, and the API's cookies work as they do in production.
const api = process.env.API_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/auth": api, "/assistant": api } },
});

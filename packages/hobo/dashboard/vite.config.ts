/// <reference types="vitest/config" />
import { resolve } from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// Where Hobo's own dashboard answers: `npm run dev` asks it for what to show.
const HOBO = process.env.HOBO_DASHBOARD ?? "http://127.0.0.1:8767"

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Relative, so the page works wherever Hobo serves it from.
  base: "./",
  resolve: {
    alias: {
      "@": resolve(import.meta.dirname, "./src"),
    },
  },
  build: {
    // Built into the Python package and kept in git: Hobo serves these files, and
    // running it needs no Node.
    outDir: resolve(import.meta.dirname, "../src/hobo/dashboard_dist"),
    emptyOutDir: true,
    // One file of some 790 kB, most of it the chart. It is served from the machine
    // the browser is on, so splitting it up would save no one a wait.
    chunkSizeWarningLimit: 1000,
  },
  test: {
    include: ["src/**/*.test.ts"],
    // A zone where the clocks change, on days the tests name: a day of 23 or 25 hours
    // is where a reckoning of days by 24 hours goes wrong.
    env: { TZ: "Europe/Berlin" },
  },
  server: {
    // Hobo turns away a request under any name but its machine's, so the request is
    // passed on under Hobo's own.
    proxy: {
      "/state": { target: HOBO, changeOrigin: true },
      "/events": { target: HOBO, changeOrigin: true },
      "/conversation": { target: HOBO, changeOrigin: true },
      "/login": { target: HOBO, changeOrigin: true },
      "/hobo-ca.crt": { target: HOBO, changeOrigin: true },
    },
  },
})

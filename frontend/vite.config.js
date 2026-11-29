
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ command }) => ({
  plugins: [react()],

  // Use /app/ for production assets.
  // Keep / for local development.
  base: command === "build" ? "/app/" : "/",

  server: {
    proxy: {
      "/account/setup": {
        target: "http://127.0.0.1:8000",
        changeOrigin: false,
      },
      "/passwordchange": {
        target: "http://127.0.0.1:8000",
        changeOrigin: false,
      },
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
}));

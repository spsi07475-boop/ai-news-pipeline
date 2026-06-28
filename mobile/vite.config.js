import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig(({ mode }) => {
  return {
    plugins: [react()],
    // base './' is required for Capacitor — makes all asset paths relative
    // so the WebView inside the APK can load them from the local filesystem.
    base: "./",
    build: {
      outDir: mode === "admin" ? "dist-admin" : "dist-user",
      // Increase chunk size warning limit for Capacitor bundling
      chunkSizeWarningLimit: 800,
    },
  };
});

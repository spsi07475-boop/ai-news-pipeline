import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import fs from "node:fs";
import path from "node:path";

const packageJson = JSON.parse(fs.readFileSync(new URL("./package.json", import.meta.url), "utf-8"));
const buildTime = new Date().toISOString();

function writeVersionManifest() {
  return {
    name: "write-version-manifest",
    buildStart() {
      const manifest = {
        version: packageJson.version,
        buildTime,
      };
      const publicDir = path.resolve(process.cwd(), "public");
      fs.mkdirSync(publicDir, { recursive: true });
      fs.writeFileSync(
        path.join(publicDir, "app-version.json"),
        `${JSON.stringify(manifest, null, 2)}\n`,
        "utf-8"
      );
    },
  };
}

export default defineConfig({
  server: {
    allowedHosts: true,
  },
  plugins: [writeVersionManifest(), react()],
  define: {
    __APP_VERSION__: JSON.stringify(packageJson.version),
    __BUILD_TIME__: JSON.stringify(buildTime),
  },
  // base './' is required for Capacitor — makes all asset paths relative
  // so the WebView inside the APK can load them from the local filesystem.
  base: "./",
  build: {
    // Increase chunk size warning limit for Capacitor bundling
    chunkSizeWarningLimit: 800,
  },
});

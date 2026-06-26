import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import fs from "node:fs";
import path from "node:path";

const packageJson = JSON.parse(fs.readFileSync(new URL("./package.json", import.meta.url), "utf-8"));
const buildTime = new Date().toISOString();

// GitHub repo where APKs are published as GitHub Releases
const GITHUB_REPO = "spsi07475-boop/ai-news-pipeline";
// The "latest" permalink always resolves to the newest release automatically
const APK_URL = `https://github.com/${GITHUB_REPO}/releases/latest/download/samaya-patrika.apk`;

function writeVersionManifest() {
  return {
    name: "write-version-manifest",
    buildStart() {
      const manifest = {
        version: packageJson.version,
        buildTime,
        // Where to download the newest APK (GitHub Releases latest permalink)
        apkUrl: APK_URL,
        // Short changelog shown inside the update modal
        releaseNotes: packageJson.releaseNotes || "Bug fixes and performance improvements.",
        // Set true to block the app until the user updates (no "Later" button)
        mandatory: packageJson.mandatoryUpdate === true,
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

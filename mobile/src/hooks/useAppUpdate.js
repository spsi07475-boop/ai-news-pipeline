import { useCallback, useEffect, useMemo, useState } from "react";
import { Capacitor } from "@capacitor/core";
import { Browser } from "@capacitor/browser";

const CURRENT_BUILD = {
  version: __APP_VERSION__,
  buildTime: __BUILD_TIME__,
};

/**
 * Compares two semver strings (e.g. "1.0.0" vs "1.1.0").
 * Returns true if remote is strictly newer than local.
 */
function isNewerVersion(local, remote) {
  if (!remote || !local) return false;
  if (remote === local) return false;
  const parse = (v) => String(v).split(".").map((n) => parseInt(n, 10) || 0);
  const [la, lb, lc] = parse(local);
  const [ra, rb, rc] = parse(remote);
  if (ra !== la) return ra > la;
  if (rb !== lb) return rb > lb;
  return rc > lc;
}

function isNewerBuild(remote) {
  if (!remote) return false;
  if (remote.version && isNewerVersion(CURRENT_BUILD.version, remote.version)) return true;
  // buildTime fallback for web PWA deployments without a version bump
  if (!remote.buildTime) return false;
  const remoteTime = Date.parse(remote.buildTime);
  const currentTime = Date.parse(CURRENT_BUILD.buildTime);
  return Number.isFinite(remoteTime) && Number.isFinite(currentTime) && remoteTime > currentTime;
}

function getManifestUrl() {
  const configured = import.meta.env.VITE_UPDATE_MANIFEST_URL;
  if (configured) return configured;
  if (typeof window === "undefined" || window.location.protocol === "file:") return "";
  return new URL("app-version.json", window.location.href).toString();
}

export function useAppUpdate() {
  const [update, setUpdate] = useState(null);
  const [waitingWorker, setWaitingWorker] = useState(null);
  const isNative = useMemo(() => Capacitor.isNativePlatform(), []);

  /** Called when the user taps "Update Now" */
  const reloadForUpdate = useCallback(async () => {
    // Native Android: open APK URL in the system browser -> triggers download + package installer
    if (isNative && update?.apkUrl) {
      try {
        await Browser.open({ url: update.apkUrl });
      } catch {
        window.open(update.apkUrl, "_system");
      }
      return;
    }
    // Web: activate waiting service worker, or reload
    if (waitingWorker) {
      waitingWorker.postMessage({ type: "SKIP_WAITING" });
      return;
    }
    window.location.reload();
  }, [update, waitingWorker, isNative]);

  // Web/PWA: service worker update detection
  useEffect(() => {
    if (!("serviceWorker" in navigator) || isNative) return undefined;

    let reloaded = false;
    function onControllerChange() {
      if (reloaded) return;
      reloaded = true;
      window.location.reload();
    }

    navigator.serviceWorker.addEventListener("controllerchange", onControllerChange);
    navigator.serviceWorker.register("sw.js").then((registration) => {
      function watchInstallingWorker(worker) {
        worker.addEventListener("statechange", () => {
          if (worker.state === "installed" && navigator.serviceWorker.controller) {
            setWaitingWorker(worker);
            setUpdate({ title: "Update ready", releaseNotes: null, actionLabel: "Refresh", mandatory: false });
          }
        });
      }
      if (registration.waiting) {
        setWaitingWorker(registration.waiting);
        setUpdate({ title: "Update ready", releaseNotes: null, actionLabel: "Refresh", mandatory: false });
      }
      registration.addEventListener("updatefound", () => {
        if (registration.installing) watchInstallingWorker(registration.installing);
      });
      registration.update().catch(() => {});
    });

    return () => {
      navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
    };
  }, [isNative]);

  // Native Android: poll version manifest every 30 minutes
  useEffect(() => {
    const manifestUrl = getManifestUrl();
    if (!manifestUrl) return undefined;

    let cancelled = false;

    async function checkVersion() {
      try {
        const response = await fetch(`${manifestUrl}?t=${Date.now()}`, { cache: "no-store" });
        if (!response.ok) return;
        const remote = await response.json();
        if (cancelled || !isNewerBuild(remote)) return;

        setUpdate({
          title: "Update Available",
          newVersion: remote.version || null,
          currentVersion: CURRENT_BUILD.version,
          releaseNotes: remote.releaseNotes || (isNative
            ? "A new version of Samaya Patrika is ready."
            : "A newer version is ready."),
          actionLabel: isNative ? "Update Now" : "Refresh",
          apkUrl: isNative ? (remote.apkUrl || remote.updateUrl || null) : null,
          mandatory: remote.mandatory === true,
        });
      } catch {
        // Version checks must never block news reading
      }
    }

    checkVersion();
    const intervalId = window.setInterval(checkVersion, 30 * 60 * 1000);

    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [isNative]);

  return {
    update,
    dismissUpdate: () => setUpdate(null),
    reloadForUpdate,
  };
}

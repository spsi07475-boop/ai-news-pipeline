import { useCallback, useEffect, useMemo, useState } from "react";
import { Capacitor } from "@capacitor/core";

const CURRENT_BUILD = {
  version: __APP_VERSION__,
  buildTime: __BUILD_TIME__,
};

function isNewerBuild(remote) {
  if (!remote) return false;
  if (remote.version && remote.version !== CURRENT_BUILD.version) return true;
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

  const reloadForUpdate = useCallback(() => {
    if (waitingWorker) {
      waitingWorker.postMessage({ type: "SKIP_WAITING" });
      return;
    }
    if (update?.url) {
      window.location.href = update.url;
      return;
    }
    window.location.reload();
  }, [update, waitingWorker]);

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
            setUpdate({
              title: "Update ready",
              message: "A newer version is ready.",
              actionLabel: "Refresh",
            });
          }
        });
      }

      if (registration.waiting) {
        setWaitingWorker(registration.waiting);
        setUpdate({
          title: "Update ready",
          message: "A newer version is ready.",
          actionLabel: "Refresh",
        });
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
          title: isNative ? "App update available" : "Update ready",
          message: remote.message || (isNative ? "Install the latest app version." : "A newer version is ready."),
          actionLabel: isNative ? "Update" : "Refresh",
          url: isNative ? remote.apkUrl || remote.updateUrl || remote.webUrl : null,
        });
      } catch {
        // Version checks must never block normal news reading.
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

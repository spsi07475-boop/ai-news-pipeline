import { Capacitor } from "@capacitor/core";
import { PushNotifications } from "@capacitor/push-notifications";
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { registerDeviceToken } from "../services/newsApi";

const CHANNEL_ID = "breaking-news";

function normalizeNotification(notification) {
  return {
    title: notification?.title || "Samaya Patrika",
    body: notification?.body || "A new story is ready to read.",
    slug: notification?.data?.articleSlug || notification?.data?.articleId || "",
  };
}

export function usePushNotifications() {
  const navigate = useNavigate();
  const [notification, setNotification] = useState(null);

  const dismissNotification = useCallback(() => setNotification(null), []);
  const openNotification = useCallback((item) => {
    if (item?.slug) navigate(`/article/${encodeURIComponent(item.slug)}`);
    setNotification(null);
  }, [navigate]);

  useEffect(() => {
    if (import.meta.env.DEV && new URLSearchParams(window.location.search).has("notificationPreview")) {
      setNotification({
        title: "Samaya Patrika • Breaking News",
        body: "A major local update has just been published. Tap to read the complete story.",
        slug: "notification-preview",
      });
      return undefined;
    }
    if (!Capacitor.isNativePlatform()) return undefined;

    let active = true;
    const handles = [];

    async function setup() {
      try {
        await PushNotifications.createChannel({
          id: CHANNEL_ID,
          name: "Breaking News",
          description: "Important breaking stories from Samaya Patrika",
          importance: 5,
          visibility: 1,
          vibration: true,
          lights: true,
          lightColor: "#B22B1D",
        });

        handles.push(await PushNotifications.addListener("registration", async ({ value }) => {
          try {
            await registerDeviceToken(value);
          } catch (error) {
            console.warn("Notification registration could not be completed.", error);
          }
        }));
        handles.push(await PushNotifications.addListener("registrationError", (error) => {
          console.warn("Push notification registration failed.", error);
        }));
        handles.push(await PushNotifications.addListener("pushNotificationReceived", (item) => {
          if (active) setNotification(normalizeNotification(item));
        }));
        handles.push(await PushNotifications.addListener("pushNotificationActionPerformed", ({ notification: item }) => {
          openNotification(normalizeNotification(item));
        }));

        const permission = await PushNotifications.checkPermissions();
        const result = permission.receive === "prompt"
          ? await PushNotifications.requestPermissions()
          : permission;
        if (result.receive === "granted") await PushNotifications.register();
      } catch (error) {
        console.warn("Push notifications are unavailable on this device.", error);
      }
    }

    setup();
    return () => {
      active = false;
      handles.forEach((handle) => handle.remove());
    };
  }, [openNotification]);

  useEffect(() => {
    if (!notification) return undefined;
    if (import.meta.env.DEV && new URLSearchParams(window.location.search).has("notificationPreview")) {
      return undefined;
    }
    const timer = window.setTimeout(() => setNotification(null), 7000);
    return () => window.clearTimeout(timer);
  }, [notification]);

  return { notification, dismissNotification, openNotification };
}

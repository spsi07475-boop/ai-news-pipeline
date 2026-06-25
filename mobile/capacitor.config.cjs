/** @type {import('@capacitor/cli').CapacitorConfig} */
const config = {
  // Unique app identifier — used in Play Store listing
  appId: "com.samayapatrika.app",
  appName: "Samaya Patrika",

  // Vite build output directory
  webDir: "dist",

  // Android-specific configuration
  android: {
    allowMixedContent: false,
  },

  plugins: {
    SplashScreen: {
      launchShowDuration: 2000,
      launchAutoHide: true,
      backgroundColor: "#132238",
      androidSplashResourceName: "splash",
      showSpinner: false,
    },
    StatusBar: {
      style: "DARK",
      backgroundColor: "#132238",
    },
  },
};

module.exports = config;

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          50: "#f7f8fa",
          100: "#eceff3",
          200: "#d9dee7",
          300: "#b8c1cf",
          400: "#8996a8",
          500: "#667385",
          600: "#4b5565",
          700: "#354153",
          800: "#202b3a",
          900: "#111827",
          950: "#0b1220",
        },
        patrika: {
          paper: "#faf9f8",
          surface: "#ffffff",
          "muted-surface": "#f5f1ed",
          ink: "#000101",
          navy: "#001a42",
          blue: "#001a42",
          marigold: "#b22b1d",
          line: "#e2e2e2",
          muted: "#66615c",
          dark: "#00112e",
          "dark-surface": "#041b3d",
        },
      },
      fontFamily: {
        editorial: ['"Playfair Display"', "Georgia", "serif"],
        sans: ['"Plus Jakarta Sans"', "Inter", "ui-sans-serif", "system-ui", "sans-serif"],
      },
      boxShadow: {
        lift: "0 18px 48px rgba(0, 26, 66, 0.12)",
      },
    },
  },
  plugins: [],
};

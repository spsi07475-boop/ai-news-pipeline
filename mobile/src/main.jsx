import React from "react";
import ReactDOM from "react-dom/client";
import { HashRouter } from "react-router-dom";
import App from "./App";
import { BookmarkProvider } from "./hooks/useBookmarks";
import "./index.css";

// Note: Service workers are not used inside Capacitor APKs.
// The native WebView handles caching directly.

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <HashRouter>
      <BookmarkProvider>
        <App />
      </BookmarkProvider>
    </HashRouter>
  </React.StrictMode>
);

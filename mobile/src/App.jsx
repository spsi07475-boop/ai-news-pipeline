import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import AppHeader from "./components/AppHeader";
import AppUpdateBanner from "./components/AppUpdateBanner";
import BottomNav from "./components/BottomNav";
import OfflineBanner from "./components/OfflineBanner";
import { useAppUpdate } from "./hooks/useAppUpdate";
import { useOnlineStatus } from "./hooks/useOnlineStatus";
import { useTheme } from "./hooks/useTheme";
import About from "./pages/About";
import ArticleDetail from "./pages/ArticleDetail";
import Bookmarks from "./pages/Bookmarks";
import Categories from "./pages/Categories";
import Feed from "./pages/Feed";
import Home from "./pages/Home";
import Search from "./pages/Search";
import Settings from "./pages/Settings";
import Splash from "./pages/Splash";
import AdminDashboard from "./pages/AdminDashboard";

export default function App() {
  const isOnline = useOnlineStatus();
  const { theme, toggleTheme } = useTheme();
  const { update, dismissUpdate, reloadForUpdate } = useAppUpdate();
  const location = useLocation();

  const isSplash = location.pathname === "/";
  const isAdmin = import.meta.env.VITE_APP_MODE === "admin";

  return (
    <div className="min-h-dvh bg-patrika-paper text-patrika-ink dark:bg-patrika-dark dark:text-ink-50">
      {!isSplash && <AppHeader theme={theme} onToggleTheme={toggleTheme} />}
      {!isOnline ? <OfflineBanner /> : null}
      <main className={!isSplash ? "pb-20 md:pb-4" : ""}>
        <Routes>
          <Route path="/" element={<Splash />} />
          <Route path="/home" element={<Home />} />
          <Route path="/feed" element={<Feed />} />
          <Route path="/admin" element={isAdmin ? <AdminDashboard /> : <Navigate to="/home" replace />} />
          <Route path="/categories" element={<Categories />} />
          <Route path="/search" element={<Search />} />
          <Route path="/bookmarks" element={<Bookmarks />} />
          <Route path="/settings" element={<Settings theme={theme} onToggleTheme={toggleTheme} />} />
          <Route path="/article/:id" element={<ArticleDetail />} />
          <Route path="/about" element={<About />} />
          <Route path="*" element={<Home />} />
        </Routes>
      </main>
      <AppUpdateBanner update={update} onRefresh={reloadForUpdate} onDismiss={dismissUpdate} />
      {!isSplash && <BottomNav />}
    </div>
  );
}

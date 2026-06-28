import { Bookmark, Clapperboard, Grid3X3, Home, Info, Moon, Search, Settings, Sun, Shield } from "lucide-react";
import { NavLink } from "react-router-dom";
import { APP_NAME } from "../constants";

export default function AppHeader({ theme, onToggleTheme }) {
  const isAdmin = import.meta.env.VITE_APP_MODE === "admin";

  const DESKTOP_NAV = isAdmin
    ? [
        { to: "/home", label: "Home", icon: Home },
        { to: "/categories", label: "Categories", icon: Grid3X3 },
        { to: "/admin", label: "Admin Control", icon: Shield },
        { to: "/bookmarks", label: "Bookmarks", icon: Bookmark },
        { to: "/about", label: "About", icon: Info },
        { to: "/settings", label: "Settings", icon: Settings },
      ]
    : [
        { to: "/home", label: "Home", icon: Home },
        { to: "/feed", label: "Feed", icon: Clapperboard },
        { to: "/categories", label: "Categories", icon: Grid3X3 },
        { to: "/search", label: "Search", icon: Search },
        { to: "/bookmarks", label: "Bookmarks", icon: Bookmark },
        { to: "/about", label: "About", icon: Info },
        { to: "/settings", label: "Settings", icon: Settings },
      ];

  return (
    <header className="sticky top-0 z-30 border-b border-patrika-line bg-patrika-paper/95 backdrop-blur dark:border-white/10 dark:bg-patrika-dark/95">
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6 lg:px-8">
        <NavLink to="/home" className="flex items-center" aria-label={`${APP_NAME} home`}>
          <img src="/icons/logo.png" alt={APP_NAME} className="h-9 w-auto max-w-[13rem] object-contain" />
        </NavLink>

        <nav className="hidden items-center gap-1 md:flex" aria-label="Primary">
          {DESKTOP_NAV.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/home"}
              className={({ isActive }) =>
                `inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold transition ${
                  isActive
                    ? "bg-white text-patrika-marigold shadow-sm dark:bg-white/10 dark:text-white"
                    : "text-patrika-muted hover:bg-white hover:text-patrika-ink dark:text-white/70 dark:hover:bg-white/10 dark:hover:text-white"
                }`
              }
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              {label}
            </NavLink>
          ))}
        </nav>

        <button
          type="button"
          onClick={onToggleTheme}
          aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
          className="tap-target border border-patrika-line bg-white text-patrika-navy hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:bg-white/10 dark:text-white"
        >
          {theme === "dark" ? <Sun className="h-5 w-5" /> : <Moon className="h-5 w-5" />}
        </button>
      </div>
    </header>
  );
}

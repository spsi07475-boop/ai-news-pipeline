import { Bookmark, Clapperboard, Grid3X3, Home, Search, Settings, Shield } from "lucide-react";
import { NavLink } from "react-router-dom";

export default function BottomNav() {
  const isAdmin = import.meta.env.VITE_APP_MODE === "admin";

  const NAV_ITEMS = isAdmin
    ? [
        { to: "/home", label: "Home", icon: Home },
        { to: "/categories", label: "Categories", icon: Grid3X3 },
        { to: "/admin", label: "Admin", icon: Shield },
        { to: "/bookmarks", label: "Bookmarks", icon: Bookmark },
        { to: "/settings", label: "Settings", icon: Settings },
      ]
    : [
        { to: "/home", label: "Home", icon: Home },
        { to: "/feed", label: "Feed", icon: Clapperboard },
        { to: "/categories", label: "Categories", icon: Grid3X3 },
        { to: "/search", label: "Search", icon: Search },
        { to: "/settings", label: "Settings", icon: Settings },
      ];

  return (
    <nav
      aria-label="Primary"
      className="fixed inset-x-0 bottom-0 z-40 border-t border-patrika-line bg-white/95 px-2 pb-[max(env(safe-area-inset-bottom),0.5rem)] pt-1 shadow-[0_-12px_28px_rgba(0,26,66,0.08)] backdrop-blur md:hidden dark:border-white/10 dark:bg-patrika-dark/95"
    >
      <div className="mx-auto grid max-w-md grid-cols-5 gap-1">
        {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            end={to === "/home"}
            aria-label={label}
            className={({ isActive }) =>
              `relative flex h-14 min-w-0 flex-col items-center justify-center gap-1 rounded-md px-0.5 text-[10px] font-bold transition ${
                isActive
                  ? "text-patrika-marigold before:absolute before:top-0 before:h-0.5 before:w-9 before:bg-patrika-marigold dark:text-white dark:before:bg-white"
                  : "text-patrika-muted hover:bg-patrika-muted-surface dark:text-white/60 dark:hover:bg-white/10"
              }`
            }
          >
            <Icon className="h-5 w-5" aria-hidden="true" />
            <span className="w-full truncate text-center">{label}</span>
          </NavLink>
        ))}
      </div>
    </nav>
  );
}

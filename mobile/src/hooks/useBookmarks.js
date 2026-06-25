import { createContext, createElement, useCallback, useContext, useEffect, useMemo, useState } from "react";

const STORAGE_KEY = "samaya-patrika-bookmarks";
const BookmarkContext = createContext(null);

function readBookmarks() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
    return Array.isArray(stored) ? stored : [];
  } catch {
    return [];
  }
}

export function BookmarkProvider({ children }) {
  const [bookmarks, setBookmarks] = useState(readBookmarks);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(bookmarks));
    } catch {
      // Storage can be unavailable in strict privacy modes; bookmarks still work for the session.
    }
  }, [bookmarks]);

  const isBookmarked = useCallback(
    (id) => bookmarks.some((article) => article.id === id),
    [bookmarks]
  );

  const toggleBookmark = useCallback((article) => {
    setBookmarks((current) => {
      if (current.some((item) => item.id === article.id)) {
        return current.filter((item) => item.id !== article.id);
      }
      return [{ ...article, bookmarkedAt: new Date().toISOString() }, ...current];
    });
  }, []);

  const value = useMemo(
    () => ({ bookmarks, isBookmarked, toggleBookmark }),
    [bookmarks, isBookmarked, toggleBookmark]
  );

  return createElement(BookmarkContext.Provider, { value }, children);
}

export function useBookmarks() {
  const context = useContext(BookmarkContext);
  if (!context) {
    throw new Error("useBookmarks must be used within BookmarkProvider.");
  }
  return context;
}

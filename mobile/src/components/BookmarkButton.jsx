import { Bookmark } from "lucide-react";
import { useBookmarks } from "../hooks/useBookmarks";

export default function BookmarkButton({ article, variant = "icon" }) {
  const { isBookmarked, toggleBookmark } = useBookmarks();
  const active = isBookmarked(article.id);

  const label = active ? "Remove bookmark" : "Save bookmark";

  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      onClick={() => toggleBookmark(article)}
      className={
        variant === "label"
          ? "inline-flex items-center gap-2 rounded-md border border-patrika-line px-3 py-2 text-sm font-semibold text-patrika-navy transition hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:text-white"
          : "tap-target border border-patrika-line bg-white text-patrika-navy hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:bg-white/10 dark:text-white"
      }
    >
      <Bookmark className={active ? "h-5 w-5 fill-patrika-marigold text-patrika-marigold" : "h-5 w-5"} />
      {variant === "label" ? <span>{active ? "Saved" : "Save"}</span> : null}
    </button>
  );
}

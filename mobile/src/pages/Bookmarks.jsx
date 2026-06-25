import EmptyState from "../components/EmptyState";
import NewsCard from "../components/NewsCard";
import { APP_NAME } from "../constants";
import { useBookmarks } from "../hooks/useBookmarks";
import { useEffect } from "react";

export default function Bookmarks() {
  const { bookmarks } = useBookmarks();

  useEffect(() => {
    document.title = `${APP_NAME} | Bookmarks`;
  }, []);

  return (
    <div className="page-shell">
      <section className="mb-6 border-b border-patrika-line pb-6 dark:border-white/10">
        <p className="eyebrow">Saved locally</p>
        <h1 className="section-title mt-2">Your reading list.</h1>
        <p className="mt-3 max-w-2xl text-sm leading-6 text-patrika-muted dark:text-white/70">
          Bookmarks stay on this device so you can return to favorite stories quickly.
        </p>
      </section>

      {bookmarks.length === 0 ? (
        <EmptyState title="No bookmarks yet" message="Save stories from the feed to build a personal reading list." />
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          {bookmarks.map((article) => (
            <NewsCard key={article.id} article={article} />
          ))}
        </div>
      )}
    </div>
  );
}

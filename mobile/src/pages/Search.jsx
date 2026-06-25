import { Search as SearchIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import LoadingSkeleton from "../components/LoadingSkeleton";
import NewsCard from "../components/NewsCard";
import { APP_NAME } from "../constants";
import { searchNews } from "../services/newsApi";

export default function Search() {
  const [searchParams, setSearchParams] = useSearchParams();
  const activeQuery = searchParams.get("q") || "";
  const [query, setQuery] = useState(activeQuery);
  const [articles, setArticles] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const runSearch = useCallback(async (value) => {
    const trimmed = value.trim();
    if (!trimmed) {
      setArticles([]);
      setError("");
      setLoading(false);
      return;
    }

    setLoading(true);
    setError("");
    try {
      const data = await searchNews(trimmed);
      setArticles(data);
    } catch (err) {
      setError(err.message || "Search failed.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    document.title = activeQuery ? `${APP_NAME} | Search: ${activeQuery}` : `${APP_NAME} | Search`;
    setQuery(activeQuery);
    runSearch(activeQuery);
  }, [activeQuery, runSearch]);

  function handleSubmit(event) {
    event.preventDefault();
    const trimmed = query.trim();
    setSearchParams(trimmed ? { q: trimmed } : {});
  }

  return (
    <div className="page-shell">
      <section className="mb-6 border-b border-patrika-line pb-6 dark:border-white/10">
        <p className="eyebrow">Search archive</p>
        <h1 className="section-title mt-2">Find stories by topic.</h1>
        <form onSubmit={handleSubmit} className="mt-5 flex gap-2">
          <label className="sr-only" htmlFor="news-search">
            Search Samaya Patrika
          </label>
          <input
            id="news-search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search technology, policy, markets..."
            className="min-h-12 flex-1 rounded-md border border-patrika-line bg-white px-4 text-base text-patrika-ink placeholder:text-patrika-muted dark:border-white/15 dark:bg-white/10 dark:text-white dark:placeholder:text-white/45"
          />
          <button
            type="submit"
            className="inline-flex min-h-12 items-center gap-2 rounded-md bg-patrika-navy px-4 font-bold text-white transition hover:bg-patrika-marigold dark:bg-white dark:text-patrika-navy dark:hover:bg-patrika-marigold dark:hover:text-white"
          >
            <SearchIcon className="h-5 w-5" aria-hidden="true" />
            <span className="hidden sm:inline">Search</span>
          </button>
        </form>
      </section>

      {loading ? <LoadingSkeleton count={2} /> : null}
      {!loading && error ? <ErrorState message={error} onRetry={() => runSearch(activeQuery)} /> : null}
      {!loading && !error && !activeQuery ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {["Technology", "Politics", "Markets", "Karnataka", "Sports", "Health"].map((topic) => (
            <button
              key={topic}
              type="button"
              onClick={() => setSearchParams({ q: topic })}
              className="editorial-panel p-4 text-left text-sm font-bold text-patrika-navy transition hover:border-patrika-marigold hover:text-patrika-marigold dark:text-white"
            >
              {topic}
            </button>
          ))}
        </div>
      ) : null}
      {!loading && !error && activeQuery && articles.length === 0 ? (
        <EmptyState title="No matching stories" message="Try a broader keyword or check back after the next news refresh." />
      ) : null}
      {!loading && articles.length > 0 ? (
        <div className="grid gap-4 lg:grid-cols-2">
          {articles.map((article) => (
            <NewsCard key={article.id} article={article} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

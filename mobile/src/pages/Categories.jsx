import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import CategoryTabs from "../components/CategoryTabs";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import LoadingSkeleton from "../components/LoadingSkeleton";
import NewsCard from "../components/NewsCard";
import { APP_NAME, CATEGORIES, getReaderLanguage } from "../constants";
import { getNewsByCategory } from "../services/newsApi";

export default function Categories() {
  const [searchParams, setSearchParams] = useSearchParams();
  const selected = searchParams.get("category") || "top";
  const [articles, setArticles] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const categoryLabel = useMemo(
    () => CATEGORIES.find((category) => category.value === selected)?.label || "Selected",
    [selected]
  );
  const pageTitle = selected === "top" ? "Top Stories" : `${categoryLabel} news`;
  const emptyTitle = selected === "top"
    ? "No top stories yet"
    : `No ${categoryLabel.toLowerCase()} stories yet`;

  const loadCategory = useCallback(
    async ({ refresh = false } = {}) => {
      if (refresh) setRefreshing(true);
      if (!refresh) setLoading(true);
      setError("");

      try {
        const data = await getNewsByCategory(selected);
        setArticles(data);
      } catch (err) {
        setError(err.message || "Unable to load category news.");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [selected]
  );

  useEffect(() => {
    document.title = `${APP_NAME} | ${categoryLabel}`;
    loadCategory();
  }, [categoryLabel, loadCategory]);

  function handleSelect(category) {
    setSearchParams(category === "top" ? {} : { category });
  }

  const prefLang = getReaderLanguage();
  const preferredArticles = articles.filter((art) => art.language === prefLang);
  const displayArticles = preferredArticles.length >= 5 ? preferredArticles : articles;

  return (
    <div className="page-shell">
      <section className="mb-6 space-y-5 border-b border-patrika-line pb-6 dark:border-white/10">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="eyebrow">Tailor your feed</p>
            <h1 className="section-title mt-2">{pageTitle}</h1>
          </div>
          <button
            type="button"
            onClick={() => loadCategory({ refresh: true })}
            disabled={refreshing}
            className="inline-flex items-center justify-center gap-2 rounded-md border border-patrika-line bg-white px-4 py-3 text-sm font-bold text-patrika-navy transition hover:border-patrika-marigold hover:text-patrika-marigold disabled:cursor-not-allowed disabled:opacity-60 dark:border-white/15 dark:bg-white/10 dark:text-white"
          >
            <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
            Refresh
          </button>
        </div>
        <CategoryTabs selected={selected} onSelect={handleSelect} />
      </section>

      {loading ? <LoadingSkeleton /> : null}
      {!loading && error && displayArticles.length === 0 ? (
        <ErrorState message={error} onRetry={() => loadCategory()} />
      ) : null}
      {!loading && !error && displayArticles.length === 0 ? (
        <EmptyState title={emptyTitle} />
      ) : null}
      {!loading && displayArticles.length > 0 ? (
        <div className="grid gap-4 lg:grid-cols-2">
          {displayArticles.map((article) => (
            <NewsCard key={article.id} article={article} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

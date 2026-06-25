import { ChevronDown, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import BookmarkButton from "../components/BookmarkButton";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import ShareButton from "../components/ShareButton";
import { APP_NAME } from "../constants";
import { formatDate } from "../lib/formatDate";
import { getLatestNews } from "../services/newsApi";

export default function Feed() {
  const [articles, setArticles] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const containerRef = useRef(null);
  const sectionRefs = useRef([]);
  const activeIndexRef = useRef(0);
  const scrollLockRef = useRef(false);
  const touchStartYRef = useRef(null);

  const loadFeed = useCallback(async ({ refresh = false } = {}) => {
    if (refresh) setRefreshing(true);
    else setLoading(true);
    setError("");

    try {
      const data = await getLatestNews();
      setArticles(data);
    } catch (err) {
      setError(err.message || "Unable to load the feed.");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    document.title = `${APP_NAME} | Feed`;
    loadFeed();
  }, [loadFeed]);

  useEffect(() => {
    activeIndexRef.current = 0;
    sectionRefs.current = sectionRefs.current.slice(0, articles.length);
  }, [articles.length]);

  const scrollToArticle = useCallback(
    (targetIndex) => {
      if (!articles.length || scrollLockRef.current) return;

      const nextIndex = Math.max(0, Math.min(articles.length - 1, targetIndex));
      if (nextIndex === activeIndexRef.current) return;

      scrollLockRef.current = true;
      activeIndexRef.current = nextIndex;
      sectionRefs.current[nextIndex]?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });

      window.setTimeout(() => {
        scrollLockRef.current = false;
      }, 520);
    },
    [articles.length]
  );

  const handleScroll = useCallback((event) => {
    const container = event.currentTarget;
    const pageHeight = container.clientHeight || 1;
    activeIndexRef.current = Math.max(
      0,
      Math.min(articles.length - 1, Math.round(container.scrollTop / pageHeight))
    );
  }, [articles.length]);

  const handleWheel = useCallback(
    (event) => {
      if (Math.abs(event.deltaY) < 8) return;
      event.preventDefault();
      scrollToArticle(activeIndexRef.current + (event.deltaY > 0 ? 1 : -1));
    },
    [scrollToArticle]
  );

  const handleTouchStart = useCallback((event) => {
    touchStartYRef.current = event.touches[0]?.clientY ?? null;
  }, []);

  const handleTouchEnd = useCallback(
    (event) => {
      if (touchStartYRef.current === null) return;
      const endY = event.changedTouches[0]?.clientY ?? touchStartYRef.current;
      const delta = touchStartYRef.current - endY;
      touchStartYRef.current = null;
      if (Math.abs(delta) < 24) return;
      scrollToArticle(activeIndexRef.current + (delta > 0 ? 1 : -1));
    },
    [scrollToArticle]
  );

  const handleKeyDown = useCallback(
    (event) => {
      if (event.key === "ArrowDown" || event.key === "PageDown") {
        event.preventDefault();
        scrollToArticle(activeIndexRef.current + 1);
      }
      if (event.key === "ArrowUp" || event.key === "PageUp") {
        event.preventDefault();
        scrollToArticle(activeIndexRef.current - 1);
      }
    },
    [scrollToArticle]
  );

  if (loading) {
    return (
      <div className="min-h-[calc(100dvh-4rem)] bg-patrika-paper px-4 py-6 text-patrika-ink dark:bg-patrika-dark dark:text-white">
        <div className="mx-auto flex h-[calc(100dvh-9rem)] max-w-md animate-pulse flex-col justify-end border border-patrika-line bg-white p-5 dark:border-white/10 dark:bg-patrika-dark-surface">
          <div className="mb-4 h-4 w-24 rounded bg-ink-100 dark:bg-white/20" />
          <div className="mb-3 h-8 w-5/6 rounded bg-ink-100 dark:bg-white/20" />
          <div className="h-20 rounded bg-ink-100 dark:bg-white/10" />
        </div>
      </div>
    );
  }

  if (error && articles.length === 0) {
    return (
      <div className="page-shell">
        <ErrorState message={error} onRetry={() => loadFeed()} />
      </div>
    );
  }

  if (!articles.length) {
    return (
      <div className="page-shell">
        <EmptyState title="Feed is empty" message="Published stories will appear here as swipeable cards." />
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      tabIndex={0}
      onScroll={handleScroll}
      onWheel={handleWheel}
      onTouchStart={handleTouchStart}
      onTouchEnd={handleTouchEnd}
      onKeyDown={handleKeyDown}
      className="h-[calc(100dvh-4rem)] overflow-y-auto overscroll-contain snap-y snap-mandatory bg-patrika-paper text-patrika-ink outline-none dark:bg-patrika-dark dark:text-white md:h-[calc(100dvh-4rem)]"
    >
      {articles.map((article, index) => (
        <section
          key={article.id}
          ref={(node) => {
            sectionRefs.current[index] = node;
          }}
          className="relative mx-auto flex min-h-[calc(100dvh-4rem)] max-w-md snap-start flex-col justify-end overflow-hidden border-x border-patrika-line bg-white px-5 pb-28 pt-6 shadow-sm dark:border-white/10 dark:bg-patrika-dark md:min-h-[calc(100dvh-4rem)] md:pb-8"
        >
          {article.imageUrl ? (
            <img
              src={article.imageUrl}
              alt={`${article.title} image`}
              className="absolute inset-0 h-full w-full object-cover"
            />
          ) : (
            <div className="absolute inset-0 bg-gradient-to-br from-patrika-navy via-patrika-dark-surface to-patrika-marigold" />
          )}
          <div className="absolute inset-0 bg-gradient-to-b from-black/20 via-black/35 to-black/90" />

          <div className="absolute right-4 top-4 z-10 flex items-center gap-2">
            <button
              type="button"
              onClick={() => loadFeed({ refresh: true })}
              disabled={refreshing}
              aria-label="Refresh feed"
              className="tap-target border border-white/20 bg-patrika-dark/55 text-white backdrop-blur hover:bg-patrika-dark disabled:opacity-60"
            >
              <RefreshCw className={`h-5 w-5 ${refreshing ? "animate-spin" : ""}`} />
            </button>
          </div>

          <div className="relative z-10 space-y-4">
            <div className="flex items-center gap-2">
              <span className="rounded-full bg-white px-3 py-1 text-xs font-black uppercase text-patrika-navy">
                {article.category}
              </span>
              {article.isBreaking ? (
                <span className="rounded-full bg-patrika-marigold px-3 py-1 text-xs font-black uppercase text-white">
                  Breaking
                </span>
              ) : null}
            </div>

            <div className="space-y-2">
              <p className="text-xs font-bold uppercase text-white/70">
                Published {formatDate(article.publishedAt)}
              </p>
              <h1 className="font-editorial text-4xl font-black leading-tight [overflow-wrap:anywhere]">
                {article.title}
              </h1>
              <p className="text-base font-medium leading-7 text-white/85 [overflow-wrap:anywhere]">
                {article.summary}
              </p>
            </div>

            <div className="flex items-center justify-end gap-3 border-t border-white/15 pt-4">
              <div className="flex items-center gap-2">
                <BookmarkButton article={article} />
                <ShareButton article={article} />
              </div>
            </div>

            {index < articles.length - 1 ? (
              <div className="flex items-center justify-center gap-2 text-xs font-bold uppercase text-white/55">
                <span>Swipe for next</span>
                <ChevronDown className="h-4 w-4" />
              </div>
            ) : null}
          </div>
        </section>
      ))}
    </div>
  );
}

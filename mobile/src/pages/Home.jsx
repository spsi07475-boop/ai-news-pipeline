import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import SkeletonLoader from "../components/SkeletonLoader";
import NewsCard from "../components/NewsCard";
import { APP_NAME, getReaderLanguage } from "../constants";
import { getCachedHomepage, getHomepage, getLiveStatus } from "../services/newsApi";

function getSliceWithWrap(arr, start, count) {
  if (!arr || arr.length === 0) return [];
  const result = [];
  for (let i = 0; i < count; i++) {
    result.push(arr[(start + i) % arr.length]);
  }
  const seen = new Set();
  return result.filter(item => {
    if (seen.has(item.id)) return false;
    seen.add(item.id);
    return true;
  });
}

function shuffleArray(array) {
  const arr = [...array];
  for (let i = arr.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [arr[i], arr[j]] = [arr[j], arr[i]];
  }
  return arr;
}

export default function Home() {
  const cachedHomepage = getCachedHomepage();
  const navigate = useNavigate();
  const [rawBreaking, setRawBreaking] = useState(cachedHomepage?.breaking || []);
  const [rawLatest, setRawLatest] = useState(cachedHomepage?.latest || []);
  const [refreshCount, setRefreshCount] = useState(0);
  const [loading, setLoading] = useState(!cachedHomepage);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [lastStatus, setLastStatus] = useState({ latestUpdatedAt: null, breakingCount: 0 });

  const loadNews = useCallback(async ({ refresh = false } = {}) => {
    if (refresh) {
      setRefreshing(true);
      setRefreshCount((prev) => prev + 1);
    } else if (!getCachedHomepage()) {
      setLoading(true);
      setRefreshCount(0);
    }
    setError("");

    try {
      const [data, status] = await Promise.all([getHomepage(), getLiveStatus()]);
      setRawBreaking(data.breaking || []);
      setRawLatest(data.latest || []);
      if (status) {
        setLastStatus({
          latestUpdatedAt: status.latest_updated_at || null,
          breakingCount: status.breaking_count || 0,
        });
      }
    } catch (err) {
      setError(err.message || "Unable to load latest news.");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    document.title = `${APP_NAME} | Latest News`;
    loadNews();
  }, [loadNews]);

  useEffect(() => {
    const interval = setInterval(async () => {
      try {
        const status = await getLiveStatus();
        if (
          status &&
          (status.latest_updated_at !== lastStatus.latestUpdatedAt ||
            status.breaking_count !== lastStatus.breakingCount)
        ) {
          console.log("Live news status updated, re-fetching news...", status);
          loadNews();
        }
      } catch (err) {
        console.warn("Silent polling error:", err);
      }
    }, 20000); // Poll every 20 seconds
    return () => clearInterval(interval);
  }, [lastStatus, loadNews]);

  const prefLang = getReaderLanguage();
  const preferredBreaking = rawBreaking.filter((art) => art.language === prefLang);
  const displayBreaking = preferredBreaking.length > 0 ? preferredBreaking : rawBreaking;

  const preferredLatest = rawLatest.filter((art) => art.language === prefLang);
  const displayLatest = preferredLatest.length >= 5 ? preferredLatest : rawLatest;

  if (displayBreaking.length > 0 || displayLatest.length > 0) {
    if (refreshCount >= 6) {
      // Mixed format with already shown news
      breaking = shuffleArray(displayBreaking).slice(0, 1);
      latest = shuffleArray(displayLatest).slice(0, 3);
    } else {
      // Partition slices: new news shows up
      breaking = getSliceWithWrap(displayBreaking, refreshCount, 1);
      latest = getSliceWithWrap(displayLatest, refreshCount * 3, 3);
    }
  }

  const allArticles = [...breaking, ...latest];
  
  // The first breaking article can be shown in the banner.
  // The rest are listed normally.
  const latestBreaking = breaking[0];
  
  // We want to avoid listing the same article twice on the page
  const filteredLatest = latest.filter(
    (art) => !latestBreaking || art.id !== latestBreaking.id
  );
  
  const restBreaking = breaking.slice(1);
  const displayArticles = [...restBreaking, ...filteredLatest];
  
  const featured = displayArticles[0];
  const rest = displayArticles.slice(1);
  const hasArticles = allArticles.length > 0;

  return (
    <div className="page-shell">
      {latestBreaking && (
        <div 
          onClick={() => navigate(`/article/${latestBreaking.slug || latestBreaking.id}`)}
          className="mb-6 flex cursor-pointer items-center gap-3 bg-patrika-marigold px-4 py-3 text-white shadow-md transition hover:bg-patrika-navy"
        >
          <span className="rounded bg-white px-2.5 py-1 text-[10px] font-black uppercase text-patrika-marigold tracking-wider">
            Breaking
          </span>
          <span className="flex-1 text-sm font-bold truncate">
            {latestBreaking.title}
          </span>
          <span className="text-xs font-black shrink-0">READ NOW &rarr;</span>
        </div>
      )}

      <section className="mb-6 flex flex-col gap-4 border-b border-patrika-line pb-6 dark:border-white/10 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="eyebrow">Today's paper</p>
          <h1 className="section-title mt-2 font-editorial text-4xl font-black sm:text-5xl">Latest stories.</h1>
          <p className="mt-3 max-w-2xl text-sm leading-6 text-patrika-muted dark:text-white/70">
            A focused reading experience for important updates, local coverage, and daily headlines.
          </p>
        </div>
        <button
          type="button"
          onClick={() => loadNews({ refresh: true })}
          disabled={refreshing}
          className="inline-flex items-center justify-center gap-2 rounded-md border border-patrika-line bg-white px-4 py-3 text-sm font-bold text-patrika-navy transition hover:border-patrika-marigold hover:text-patrika-marigold disabled:cursor-not-allowed disabled:opacity-60 dark:border-white/15 dark:bg-white/10 dark:text-white"
        >
          <RefreshCw
            className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          Refresh
        </button>
      </section>

      {loading ? <SkeletonLoader /> : null}

      {!loading && error && !hasArticles ? (
        <ErrorState message={error} onRetry={() => loadNews()} />
      ) : null}

      {!loading && !error && !hasArticles ? (
        <EmptyState message="The latest feed is empty. Fresh stories will appear here as soon as they are available." />
      ) : null}

      {!loading && hasArticles ? (
        <div className="space-y-4">
          {error ? (
          <p className="border border-amber-300 bg-amber-50 px-4 py-3 text-sm font-semibold text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-100">
              Showing previously loaded stories while the latest refresh is unavailable.
            </p>
          ) : null}

          {/* Breaking news badge row */}
          {breaking.length > 0 ? (
            <div className="mb-2 flex items-center gap-2">
              <span className="rounded-full bg-patrika-marigold px-3 py-1 text-xs font-bold uppercase text-white">
                Live Coverage
              </span>
              <span className="text-xs font-semibold text-patrika-muted dark:text-white/60">
                {breaking.length} active breaking {breaking.length === 1 ? "story" : "stories"}
              </span>
            </div>
          ) : null}

          {featured ? <NewsCard article={featured} featured /> : null}
          <div className="grid gap-4 lg:grid-cols-2">
            {rest.map((article) => (
              <NewsCard key={article.id} article={article} />
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

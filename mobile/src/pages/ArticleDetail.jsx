import { ArrowLeft, ArrowUpRight, Clock3 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import BookmarkButton from "../components/BookmarkButton";
import EmptyState from "../components/EmptyState";
import ErrorState from "../components/ErrorState";
import LoadingSkeleton from "../components/LoadingSkeleton";
import ShareButton from "../components/ShareButton";
import { APP_NAME } from "../constants";
import { useBookmarks } from "../hooks/useBookmarks";
import { formatDate } from "../lib/formatDate";
import { getArticleBySlug, getLatestNews } from "../services/newsApi";

export default function ArticleDetail() {
  const { id } = useParams();
  const { state } = useLocation();
  const navigate = useNavigate();
  const { bookmarks } = useBookmarks();

  // Use article passed via navigation state, or find in bookmarks as initial data
  const initialArticle =
    state?.article ||
    bookmarks.find((item) => item.id === id || item.slug === id) ||
    null;

  const [article, setArticle] = useState(initialArticle);
  const [loading, setLoading] = useState(!initialArticle);
  const [error, setError] = useState("");

  const loadArticle = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      // Prefer slug-based fetch for full content (content field)
      const slug = initialArticle?.slug || id;
      if (slug && !/^[0-9]+$/.test(slug)) {
        // id looks like a slug string, so use the slug endpoint.
        const full = await getArticleBySlug(slug);
        setArticle(full);
      } else {
        // Fall back: scan the latest news list by id
        const data = await getLatestNews();
        setArticle(data.find((item) => item.id === id) || null);
      }
    } catch (err) {
      // If full fetch fails but we already have summary data, keep it
      if (!article) {
        setError(err.message || "Unable to load this story.");
      }
    } finally {
      setLoading(false);
    }
  }, [id, initialArticle]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    document.title = article
      ? `${article.title} | ${APP_NAME}`
      : `${APP_NAME} | Story`;

    // If we already have full content, no need to fetch again
    if (article?.content) {
      setLoading(false);
      return;
    }
    loadArticle();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps


  return (
    <div className="page-shell max-w-4xl">
      <button
        type="button"
        onClick={() => navigate(-1)}
        className="mb-5 inline-flex items-center gap-2 rounded-md border border-patrika-line bg-white px-4 py-3 text-sm font-bold text-patrika-navy transition hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:bg-white/10 dark:text-white"
      >
        <ArrowLeft className="h-4 w-4" aria-hidden="true" />
        Back
      </button>

      {loading ? <LoadingSkeleton count={1} /> : null}
      {!loading && error && !article ? (
        <ErrorState message={error} onRetry={loadArticle} />
      ) : null}
      {!loading && !error && !article ? (
        <EmptyState
          title="Story not found"
          message="This story may no longer be available. Try searching for it."
        />
      ) : null}

      {article ? (
        <article className="overflow-hidden border border-patrika-line bg-white dark:border-white/10 dark:bg-patrika-dark-surface">
          {article.imageUrl ? (
            <img
              src={article.imageUrl}
              alt={`${article.title} image`}
              onError={(event) => {
                event.currentTarget.onerror = null;
                event.currentTarget.src = "/icons/logo.png";
                event.currentTarget.alt = APP_NAME;
              }}
              className="h-72 w-full bg-patrika-muted-surface object-contain p-1 dark:bg-white/10 sm:h-96"
            />
          ) : (
            <div className="grid h-72 place-items-center bg-patrika-navy px-8 text-center font-editorial text-5xl font-bold text-white">
              {APP_NAME}
            </div>
          )}

          <div className="p-5 sm:p-8">
            <p className="eyebrow">{article.category}</p>
            {article.isBreaking && (
              <span className="mt-2 inline-block rounded-full bg-patrika-marigold px-3 py-1 text-xs font-bold uppercase text-white">
                Breaking News
              </span>
            )}
            <h1 className="mt-3 font-editorial text-4xl font-bold leading-tight text-patrika-ink [overflow-wrap:anywhere] dark:text-white sm:text-5xl">
              {article.title}
            </h1>

            <div className="mt-4 flex flex-wrap items-center gap-2 text-sm font-semibold text-patrika-muted dark:text-white/60">
              <span>{article.sourceName || "Unknown source"}</span><span aria-hidden="true">/</span>
              <span>{article.language === "kn" ? "ಕನ್ನಡ" : "English"}</span><span aria-hidden="true">/</span>
              <time dateTime={article.publishedAt}>
                Published {formatDate(article.publishedAt)}
              </time>
              {article.author ? (
                <>
                  <span aria-hidden="true">/</span>
                  <span>{article.author}</span>
                </>
              ) : null}
            </div>

            {/* Tags */}
            {article.tags && article.tags.length > 0 ? (
              <div className="mt-4 flex flex-wrap gap-2">
                {article.tags.map((tag) => (
                  <span
                    key={tag}
                    className="rounded-full border border-patrika-line px-3 py-1 text-xs font-semibold text-patrika-muted dark:border-white/15 dark:text-white/70"
                  >
                    {tag}
                  </span>
                ))}
              </div>
            ) : null}

            {/* Summary */}
            <p className="mt-6 text-lg leading-8 text-patrika-muted [overflow-wrap:anywhere] dark:text-white/80">
              {article.summary}
            </p>

            {/* Full content if available */}
            {article.content && article.content !== article.summary ? (
              <div className="mt-6 space-y-4 text-base leading-8 text-patrika-muted [overflow-wrap:anywhere] dark:text-white/80">
                {article.content.split("\n\n").map((para, i) =>
                  para.trim() ? <p key={i}>{para.trim()}</p> : null
                )}
              </div>
            ) : null}

            <div className="mt-6 flex flex-wrap gap-3">
              <BookmarkButton article={article} variant="label" />
              <ShareButton article={article} variant="label" />
            </div>
          </div>
        </article>
      ) : null}

      <div className="mt-5">
        <Link
          to="/about"
          className="text-sm font-bold text-patrika-marigold hover:underline"
        >
          About Samaya Patrika
        </Link>
      </div>
    </div>
  );
}

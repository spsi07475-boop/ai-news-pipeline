import { Clock3 } from "lucide-react";
import { Link } from "react-router-dom";
import { APP_NAME } from "../constants";
import { formatDate } from "../lib/formatDate";
import BookmarkButton from "./BookmarkButton";
import ShareButton from "./ShareButton";

export default function NewsCard({ article, featured = false }) {
  const imageAlt = article.imageUrl ? `${article.title} image` : "";

  return (
    <article
      className={`group overflow-hidden border border-patrika-line bg-white transition hover:border-patrika-marigold hover:shadow-lift dark:border-white/10 dark:bg-patrika-dark-surface dark:hover:border-white/30 ${
        featured ? "lg:grid lg:grid-cols-[1.05fr_0.95fr]" : ""
      }`}
    >
      <Link
        to={`/article/${encodeURIComponent(article.id)}`}
        state={{ article }}
        className="block"
        aria-label={`Read summary: ${article.title}`}
      >
        <div className={`relative overflow-hidden bg-patrika-muted-surface dark:bg-white/10 ${featured ? "h-72 lg:h-full" : "h-52"}`}>
          {article.imageUrl ? (
            <img
              src={article.imageUrl}
              alt={imageAlt}
              loading="lazy"
              onError={(event) => {
                event.currentTarget.onerror = null;
                event.currentTarget.src = "/icons/logo.png";
                event.currentTarget.alt = APP_NAME;
              }}
              className="h-full w-full object-contain p-1 transition duration-300 group-hover:scale-[1.02]"
            />
          ) : (
            <div className="flex h-full items-center justify-center bg-patrika-navy px-8 text-center font-editorial text-4xl font-bold text-white">
              {APP_NAME}
            </div>
          )}
          <span className="absolute left-4 top-4 rounded-full bg-patrika-marigold px-3 py-1 text-xs font-extrabold uppercase text-white shadow-sm">
            {article.category}
          </span>
        </div>
      </Link>

      <div className="flex h-full flex-col p-5 sm:p-6">
        <div className="flex flex-wrap items-center gap-2 text-xs font-semibold text-patrika-muted dark:text-white/60">
          <span>{article.sourceName || "Unknown source"}</span>
          <span aria-hidden="true">/</span>
          <span>{article.language === "kn" ? "ಕನ್ನಡ" : "English"}</span>
          <span aria-hidden="true">/</span>
          <time dateTime={article.publishedAt}>
            Published {formatDate(article.publishedAt)}
          </time>
          {article.readTime ? (
            <>
              <span aria-hidden="true">/</span>
              <span className="inline-flex items-center gap-1">
                <Clock3 className="h-3.5 w-3.5" aria-hidden="true" />
                {article.readTime}
              </span>
            </>
          ) : null}
        </div>

        <Link to={`/article/${encodeURIComponent(article.id)}`} state={{ article }} className="mt-3 block">
          <h2 className="font-editorial text-2xl font-bold leading-tight text-patrika-ink transition [overflow-wrap:anywhere] group-hover:text-patrika-marigold dark:text-white sm:text-3xl">
            {article.title}
          </h2>
        </Link>

        <p className="mt-3 text-base leading-7 text-patrika-muted [overflow-wrap:anywhere] dark:text-white/75">
          {article.summary}
        </p>

        <div className="mt-5 flex flex-wrap items-center justify-end gap-3 border-t border-patrika-line pt-4 dark:border-white/10">
          <div className="flex items-center gap-2">
            <BookmarkButton article={article} />
            <ShareButton article={article} />
          </div>
        </div>
      </div>
    </article>
  );
}

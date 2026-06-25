import { ExternalLink } from "lucide-react";
import { useEffect } from "react";
import { Link } from "react-router-dom";
import { APP_NAME } from "../constants";

export default function About() {
  useEffect(() => {
    document.title = `${APP_NAME} | About`;
  }, []);

  return (
    <div className="page-shell max-w-4xl">
      <section className="editorial-panel p-6 sm:p-8">
        <p className="eyebrow">About the publication</p>
        <h1 className="mt-3 font-editorial text-4xl font-bold leading-tight text-patrika-ink dark:text-white sm:text-5xl">
          Samaya Patrika
        </h1>
        <p className="mt-5 text-lg leading-8 text-patrika-muted dark:text-white/80">
          Samaya Patrika is a short news app for concise daily stories, local updates, and important headlines.
        </p>
        <p className="mt-4 text-base leading-7 text-patrika-muted dark:text-white/70">
          The app is designed for a clean, distraction-free reading experience with quick summaries and full story views.
        </p>
        <p className="mt-4 text-base leading-7 text-patrika-muted dark:text-white/70">
          Samaya Patrika stores only local preferences such as bookmarks and theme selection, keeping your reading private and secure.
        </p>
        <Link
          to="/"
          className="mt-6 inline-flex items-center gap-2 rounded-md bg-patrika-navy px-4 py-3 text-sm font-bold text-white transition hover:bg-patrika-marigold dark:bg-white dark:text-patrika-navy dark:hover:bg-patrika-marigold dark:hover:text-white"
        >
          Return to latest news
          <ExternalLink className="h-4 w-4" aria-hidden="true" />
        </Link>
      </section>
    </div>
  );
}

import { RefreshCw, TriangleAlert } from "lucide-react";

export default function ErrorState({ title = "We could not load the news", message, onRetry }) {
  return (
    <section className="border border-red-200 bg-red-50 p-6 text-center dark:border-red-400/40 dark:bg-red-500/10">
      <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-white text-red-700 dark:bg-white/10 dark:text-red-100">
        <TriangleAlert className="h-6 w-6" aria-hidden="true" />
      </div>
      <h2 className="mt-4 font-editorial text-2xl font-bold text-patrika-ink dark:text-white">{title}</h2>
      <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-patrika-muted dark:text-white/70">
        {message || "Please try again in a moment."}
      </p>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="mt-5 inline-flex items-center gap-2 rounded-md bg-patrika-navy px-4 py-3 text-sm font-bold text-white transition hover:bg-patrika-marigold dark:bg-white dark:text-patrika-navy dark:hover:bg-patrika-marigold dark:hover:text-white"
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Retry
        </button>
      ) : null}
    </section>
  );
}

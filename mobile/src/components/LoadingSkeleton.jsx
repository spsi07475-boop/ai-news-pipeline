export default function LoadingSkeleton({ count = 4 }) {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {Array.from({ length: count }).map((_, index) => (
        <article
          key={index}
          className="overflow-hidden rounded-2xl border border-patrika-line bg-white p-4 dark:border-ink-800 dark:bg-ink-900"
        >
          <div className="h-48 animate-pulse rounded-xl bg-ink-100 dark:bg-ink-800" />
          <div className="mt-5 space-y-3">
            <div className="h-3 w-24 animate-pulse rounded-full bg-ink-100 dark:bg-ink-800" />
            <div className="h-7 w-11/12 animate-pulse rounded bg-ink-100 dark:bg-ink-800" />
            <div className="h-7 w-3/4 animate-pulse rounded bg-ink-100 dark:bg-ink-800" />
            <div className="h-4 w-full animate-pulse rounded bg-ink-100 dark:bg-ink-800" />
            <div className="h-4 w-5/6 animate-pulse rounded bg-ink-100 dark:bg-ink-800" />
          </div>
        </article>
      ))}
    </div>
  );
}

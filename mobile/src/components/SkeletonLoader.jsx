import React from "react";

export default function SkeletonLoader() {
  return (
    <div className="space-y-6">
      {/* Featured Card Skeleton */}
      <div className="relative overflow-hidden rounded-2xl bg-ink-100 dark:bg-ink-900/40 p-6 animate-pulse">
        <div className="h-64 w-full rounded-xl bg-ink-200 dark:bg-ink-800 mb-6"></div>
        <div className="space-y-3">
          <div className="h-4 w-1/4 rounded bg-ink-200 dark:bg-ink-800"></div>
          <div className="h-8 w-3/4 rounded bg-ink-200 dark:bg-ink-800"></div>
          <div className="h-4 w-5/6 rounded bg-ink-200 dark:bg-ink-800"></div>
          <div className="h-4 w-2/3 rounded bg-ink-200 dark:bg-ink-800"></div>
        </div>
      </div>

      {/* Grid List Skeleton */}
      <div className="grid gap-6 sm:grid-cols-2">
        {[1, 2, 3, 4].map((i) => (
          <div key={i} className="rounded-xl border border-patrika-line/40 dark:border-ink-800/40 bg-patrika-surface dark:bg-ink-950 p-4 animate-pulse space-y-4">
            <div className="h-40 w-full rounded-lg bg-ink-200 dark:bg-ink-850"></div>
            <div className="space-y-2">
              <div className="h-3 w-1/3 rounded bg-ink-200 dark:bg-ink-850"></div>
              <div className="h-5 w-5/6 rounded bg-ink-200 dark:bg-ink-850"></div>
              <div className="h-3 w-2/3 rounded bg-ink-200 dark:bg-ink-850"></div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

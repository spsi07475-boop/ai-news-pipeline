import { RefreshCw, X } from "lucide-react";

export default function AppUpdateBanner({ update, onRefresh, onDismiss }) {
  if (!update) return null;

  return (
    <div className="fixed inset-x-3 bottom-20 z-50 mx-auto max-w-xl border border-ink-200 bg-white p-3 shadow-lg dark:border-white/10 dark:bg-patrika-dark-surface md:bottom-5">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center bg-patrika-blue text-white">
          <RefreshCw size={18} aria-hidden="true" />
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-bold text-patrika-ink dark:text-white">{update.title}</p>
          <p className="text-xs leading-5 text-ink-600 dark:text-ink-300">{update.message}</p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          className="shrink-0 bg-patrika-marigold px-3 py-2 text-xs font-bold text-patrika-ink"
        >
          {update.actionLabel}
        </button>
        <button
          type="button"
          aria-label="Dismiss update"
          onClick={onDismiss}
          className="tap-target shrink-0 text-ink-500 hover:text-patrika-ink dark:text-ink-300 dark:hover:text-white"
        >
          <X size={18} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}

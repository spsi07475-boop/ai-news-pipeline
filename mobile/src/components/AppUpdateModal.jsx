import { Download, Sparkles, X } from "lucide-react";

/**
 * Play Store-style update sheet.
 *
 * Props:
 *  update        – object from useAppUpdate: { title, newVersion, currentVersion,
 *                  releaseNotes, actionLabel, mandatory }
 *  onUpdate      – called when user taps the primary action button
 *  onDismiss     – called when user taps "Later" (hidden when mandatory=true)
 */
export default function AppUpdateModal({ update, onUpdate, onDismiss }) {
  if (!update) return null;

  const { title, newVersion, currentVersion, releaseNotes, actionLabel, mandatory } = update;

  return (
    /* Full-screen scrim */
    <div
      className="fixed inset-0 z-[9999] flex items-end justify-center"
      style={{ background: "rgba(0,0,0,0.55)", backdropFilter: "blur(4px)" }}
      /* Prevent tap-through on mandatory updates */
      onClick={mandatory ? undefined : onDismiss}
    >
      {/* Bottom sheet */}
      <div
        className="w-full max-w-lg overflow-hidden rounded-t-3xl bg-white dark:bg-patrika-dark-surface shadow-2xl"
        style={{ animation: "slideUp 0.32s cubic-bezier(0.22,1,0.36,1) both" }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drag handle */}
        <div className="flex justify-center pt-3 pb-1">
          <div className="h-1 w-10 rounded-full bg-ink-200 dark:bg-white/20" />
        </div>

        {/* Header row: icon + version badge */}
        <div className="flex items-center gap-4 px-6 pt-4 pb-3">
          {/* App icon placeholder */}
          <div
            className="flex h-16 w-16 shrink-0 items-center justify-center rounded-2xl shadow-md"
            style={{
              background: "linear-gradient(135deg, #1a56db 0%, #7c3aed 100%)",
            }}
          >
            <Sparkles size={28} className="text-white" />
          </div>
          <div className="flex-1 min-w-0">
            <p className="text-xs font-semibold uppercase tracking-widest text-patrika-blue dark:text-blue-400">
              Samaya Patrika
            </p>
            <h2 className="text-lg font-extrabold leading-tight text-patrika-ink dark:text-white">
              {title}
            </h2>
            {newVersion && currentVersion && (
              <p className="text-xs text-ink-500 dark:text-ink-400 mt-0.5">
                v{currentVersion} &rarr; v{newVersion}
              </p>
            )}
          </div>
          {/* Dismiss button — hidden for mandatory updates */}
          {!mandatory && (
            <button
              id="update-modal-dismiss"
              type="button"
              aria-label="Dismiss update"
              onClick={onDismiss}
              className="shrink-0 rounded-full p-2 text-ink-400 hover:bg-ink-100 dark:hover:bg-white/10 transition-colors"
            >
              <X size={20} />
            </button>
          )}
        </div>

        {/* Divider */}
        <div className="mx-6 h-px bg-ink-100 dark:bg-white/10" />

        {/* Release notes */}
        {releaseNotes && (
          <div className="px-6 py-4">
            <p className="text-xs font-semibold uppercase tracking-wider text-ink-400 dark:text-ink-500 mb-2">
              What&apos;s new
            </p>
            <p className="text-sm leading-relaxed text-patrika-ink dark:text-ink-200">
              {releaseNotes}
            </p>
          </div>
        )}

        {/* Action buttons */}
        <div className="flex flex-col gap-3 px-6 pb-8 pt-2">
          <button
            id="update-modal-confirm"
            type="button"
            onClick={onUpdate}
            className="flex items-center justify-center gap-2 w-full rounded-2xl py-4 text-sm font-bold text-white shadow-lg active:scale-95 transition-transform"
            style={{
              background: "linear-gradient(135deg, #1a56db 0%, #7c3aed 100%)",
            }}
          >
            <Download size={18} aria-hidden="true" />
            {actionLabel || "Update Now"}
          </button>

          {!mandatory && (
            <button
              id="update-modal-later"
              type="button"
              onClick={onDismiss}
              className="w-full rounded-2xl py-3 text-sm font-semibold text-ink-500 dark:text-ink-400 hover:bg-ink-100 dark:hover:bg-white/10 transition-colors"
            >
              Later
            </button>
          )}

          {mandatory && (
            <p className="text-center text-xs text-ink-400 dark:text-ink-500">
              This update is required to continue using the app.
            </p>
          )}
        </div>
      </div>

      {/* Slide-up keyframe */}
      <style>{`
        @keyframes slideUp {
          from { transform: translateY(100%); opacity: 0; }
          to   { transform: translateY(0);    opacity: 1; }
        }
      `}</style>
    </div>
  );
}

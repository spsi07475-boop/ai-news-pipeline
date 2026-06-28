import { BellRing, ChevronRight, X } from "lucide-react";

export default function NotificationToast({ notification, onDismiss, onOpen }) {
  if (!notification) return null;

  return (
    <aside className="fixed left-4 right-4 top-4 z-50 mx-auto max-w-md overflow-hidden rounded-2xl border border-white/15 bg-patrika-navy text-white shadow-2xl" role="status" aria-live="polite">
      <div className="h-1 bg-patrika-marigold" />
      <div className="flex items-start gap-3 p-4">
        <div className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-patrika-marigold text-white shadow-inner">
          <BellRing className="h-5 w-5" aria-hidden="true" />
        </div>
        <button type="button" onClick={() => onOpen(notification)} className="min-w-0 flex-1 text-left">
          <span className="block text-[11px] font-black uppercase tracking-[0.16em] text-white/60">Breaking update</span>
          <strong className="mt-1 block font-editorial text-lg leading-tight">{notification.title}</strong>
          <span className="mt-1 line-clamp-2 block text-sm leading-5 text-white/75">{notification.body}</span>
          <span className="mt-2 inline-flex items-center gap-1 text-xs font-bold text-patrika-marigold">Read story <ChevronRight className="h-3.5 w-3.5" /></span>
        </button>
        <button type="button" onClick={onDismiss} className="tap-target -mr-2 -mt-2 text-white/60 hover:text-white" aria-label="Dismiss notification">
          <X className="h-5 w-5" />
        </button>
      </div>
    </aside>
  );
}

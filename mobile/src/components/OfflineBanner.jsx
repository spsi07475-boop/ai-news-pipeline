import { WifiOff } from "lucide-react";

export default function OfflineBanner() {
  return (
    <div className="border-b border-amber-300 bg-amber-50 px-4 py-3 text-sm font-semibold text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-100">
      <div className="mx-auto flex max-w-6xl items-center gap-2">
        <WifiOff className="h-4 w-4" aria-hidden="true" />
        <span>You are offline. Samaya Patrika will keep showing already loaded stories.</span>
      </div>
    </div>
  );
}

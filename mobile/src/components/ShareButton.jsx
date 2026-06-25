import { Check, Copy, Share2 } from "lucide-react";
import { useState } from "react";

export default function ShareButton({ article, variant = "icon" }) {
  const [copied, setCopied] = useState(false);

  async function handleShare() {
    const shareData = {
      title: article.title,
      text: article.summary,
      url: window.location.href,
    };

    try {
      if (navigator.share) {
        await navigator.share(shareData);
        return;
      }

      await navigator.clipboard.writeText(shareData.url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }

  const Icon = copied ? Check : navigator.share ? Share2 : Copy;

  return (
    <button
      type="button"
      aria-label={copied ? "Article link copied" : "Share article"}
      onClick={handleShare}
      className={
        variant === "label"
          ? "inline-flex items-center gap-2 rounded-md border border-patrika-line px-3 py-2 text-sm font-semibold text-patrika-navy transition hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:text-white"
          : "tap-target border border-patrika-line bg-white text-patrika-navy hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:bg-white/10 dark:text-white"
      }
    >
      <Icon className="h-5 w-5" />
      {variant === "label" ? <span>{copied ? "Copied" : "Share"}</span> : null}
    </button>
  );
}

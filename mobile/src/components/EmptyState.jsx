import { Newspaper } from "lucide-react";

export default function EmptyState({ title = "No stories available", message }) {
  return (
    <section className="border border-dashed border-patrika-line bg-white p-8 text-center dark:border-white/15 dark:bg-patrika-dark-surface">
      <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-patrika-muted-surface text-patrika-navy dark:bg-white/10 dark:text-white">
        <Newspaper className="h-6 w-6" aria-hidden="true" />
      </div>
      <h2 className="mt-4 font-editorial text-2xl font-bold text-patrika-ink dark:text-white">{title}</h2>
      <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-patrika-muted dark:text-white/70">
        {message || "Fresh stories will appear here as soon as they are available."}
      </p>
    </section>
  );
}

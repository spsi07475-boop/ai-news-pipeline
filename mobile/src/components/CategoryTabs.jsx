import { CATEGORIES } from "../constants";

export default function CategoryTabs({ selected = "top", onSelect }) {
  return (
    <div className="-mx-4 overflow-x-auto border-y border-patrika-line bg-patrika-paper px-4 py-3 dark:border-white/10 dark:bg-patrika-dark sm:mx-0 sm:px-0" aria-label="News categories">
      <div className="flex min-w-max gap-2">
        {CATEGORIES.map((category) => {
          const active = category.value === selected;
          return (
            <button
              key={category.value}
              type="button"
              onClick={() => onSelect(category.value)}
              aria-pressed={active}
              className={`rounded-full border px-4 py-2 text-sm font-bold transition ${
                active
                  ? "border-patrika-navy bg-patrika-navy text-white dark:border-white dark:bg-white dark:text-patrika-navy"
                  : "border-patrika-line bg-white text-patrika-muted hover:border-patrika-marigold hover:text-patrika-marigold dark:border-white/15 dark:bg-white/5 dark:text-white/75"
              }`}
            >
              {category.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

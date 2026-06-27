export const APP_NAME = "Samaya Patrika";
export const LANGUAGE_STORAGE_KEY = "samaya-patrika-language";

export function getReaderLanguage() {
  try {
    return window.localStorage.getItem(LANGUAGE_STORAGE_KEY) === "kn" ? "kn" : "en";
  } catch {
    return "en";
  }
}

export const CATEGORIES = [
  { label: "Top Stories",    value: "top" },
  { label: "Breaking",       value: "breaking" },
  { label: "Politics",       value: "politics" },
  { label: "World",          value: "world" },
  { label: "Technology",     value: "technology" },
  { label: "Business",       value: "business" },
  { label: "Sports",         value: "sports" },
  { label: "Health",         value: "health" },
  { label: "Entertainment",  value: "entertainment" },
  { label: "Education",      value: "education" },
  { label: "Karnataka",      value: "karnataka" },
  { label: "Udupi",          value: "udupi" },
  { label: "Mangaluru",      value: "mangaluru" },
];

export const DEV_FALLBACK_NEWS = [
  {
    id: "dev-samaya-1",
    slug: null,
    title: "Stories are temporarily unavailable",
    summary:
      "Please try refreshing in a moment. New stories will appear here when the edition is ready.",
    imageUrl: "",
    sourceName: "Samaya Patrika",
    sourceUrl: "",
    category: "Technology",
    publishedAt: new Date().toISOString(),
    author: "Samaya Patrika",
    isBreaking: false,
    tags: [],
    content: "",
  },
];

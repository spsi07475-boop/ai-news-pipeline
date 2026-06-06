"""Free local SEO helpers for article metadata."""

import re


BREAKING_KEYWORDS = (
    "breaking",
    "urgent",
    "live",
    "alert",
    "death",
    "killed",
    "resigns",
    "earthquake",
    "fire",
    "accident",
)


def slugify(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s-]", "", text)
    return re.sub(r"[\s-]+", "-", text).strip("-") or "news"


def detect_breaking(title: str, content: str = "") -> bool:
    haystack = f"{title} {content[:300]}".lower()
    return any(keyword in haystack for keyword in BREAKING_KEYWORDS)


def build_seo_metadata(article_id: int, title: str, summary: str | None) -> dict:
    base_slug = slugify(title)[:100]
    description_source = summary or title
    meta_description = description_source[:160]
    if len(description_source) > 160:
        meta_description += "..."
    slug = f"{base_slug}-{article_id}"
    return {
        "slug": slug,
        "meta_description": meta_description,
        "og_title": title[:100],
        "og_description": meta_description,
        "canonical_url": f"/news/article/{slug}",
    }

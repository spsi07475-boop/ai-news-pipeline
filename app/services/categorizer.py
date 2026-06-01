"""
app/services/categorizer.py
─────────────────────────────────────────────────────────────────────
Assigns a category and extracts tags from the news article.
"""

import logging
from collections import Counter
from typing import Any

logger = logging.getLogger(__name__)

# Very basic heuristic dictionary for categories
_CATEGORY_KEYWORDS = {
    "Technology": [
        "software",
        "apple",
        "google",
        "ai",
        "cybersecurity",
        "tech",
        "data",
    ],
    "Business": ["economy", "stocks", "market", "startup", "revenue", "bank"],
    "Politics": ["government", "election", "senate", "policy", "president", "minister"],
    "Sports": ["football", "cricket", "basketball", "olympics", "match", "tournament"],
    "Health": ["covid", "vaccine", "disease", "hospital", "study", "health"],
    "Entertainment": ["movie", "hollywood", "actor", "music", "award", "film"],
    "World": ["global", "war", "treaty", "international", "un"],
}


def _extract_tags(text: str, num_tags: int = 5) -> list[str]:
    """Extract top 5 non-trivial words as tags."""
    if not text:
        return []

    # Same stopwords as summarizer for simplicity
    stopwords = {
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "in",
        "on",
        "at",
        "to",
        "for",
        "of",
        "with",
        "is",
    }
    words = [
        w.lower()
        for w in text.split()
        if w.isalpha() and len(w) > 4 and w.lower() not in stopwords
    ]

    most_common = Counter(words).most_common(num_tags)
    return [word for word, count in most_common]


def categorize_article(article_dict: dict[str, Any]) -> dict[str, Any]:
    """
    Categorises an article based on title and summary keywords.
    """
    out = dict(article_dict)

    title = out.get("title_en") or out.get("clean_title") or out.get("raw_title", "")
    summary = out.get("summary") or ""

    text = f"{title} {summary}".lower()

    scores = {cat: 0 for cat in _CATEGORY_KEYWORDS}
    for category, keywords in _CATEGORY_KEYWORDS.items():
        for kw in keywords:
            if kw in text:
                scores[category] += 1

    best_cat = max(scores, key=scores.get)  # type: ignore

    out["category"] = best_cat if scores[best_cat] > 0 else "General"
    out["tags"] = _extract_tags(text)

    return out

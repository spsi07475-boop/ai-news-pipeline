"""
app/services/categorizer.py
Assigns a deterministic category and extracts tags from a news article.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

ALLOWED_CATEGORIES = [
    "Politics",
    "Technology",
    "Health",
    "Sports",
    "Entertainment",
    "Business",
    "Education",
    "World",
    "General",
]

MIN_CATEGORY_SCORE = 1.0


@dataclass(frozen=True)
class KeywordRule:
    keyword: str
    weight: float = 1.0


_CATEGORY_KEYWORDS: dict[str, list[KeywordRule]] = {
    "Politics": [
        KeywordRule("election", 2.0),
        KeywordRule("elections", 2.0),
        KeywordRule("minister", 1.5),
        KeywordRule("bjp", 3.0),
        KeywordRule("congress", 3.0),
        KeywordRule("government", 1.5),
        KeywordRule("parliament", 2.0),
        KeywordRule("court", 1.5),
        KeywordRule("supreme court", 3.0),
        KeywordRule("chief minister", 2.5),
        KeywordRule("president", 1.5),
        KeywordRule("governor", 1.5),
        KeywordRule("policy", 1.0),
        KeywordRule("protest", 1.5),
        KeywordRule("protests", 1.5),
        KeywordRule("political party", 2.5),
        KeywordRule("tmc", 3.0),
        KeywordRule("mamata", 3.0),
        KeywordRule("rss", 3.0),
        KeywordRule("hc", 2.0),
        KeywordRule("high court", 2.5),
        KeywordRule("ed", 2.0),
    ],
    "Technology": [
        KeywordRule("ai", 1.5),
        KeywordRule("software", 2.0),
        KeywordRule("startup", 1.5),
        KeywordRule("microsoft", 2.5),
        KeywordRule("google", 2.0),
        KeywordRule("openai", 2.5),
        KeywordRule("meta", 2.0),
        KeywordRule("anthropic", 2.5),
        KeywordRule("cloud", 1.5),
        KeywordRule("cybersecurity", 2.0),
        KeywordRule("programming", 2.0),
        KeywordRule("smartphone", 2.0),
        KeywordRule("computer", 1.5),
        KeywordRule("internet", 1.5),
        KeywordRule("engineer", 1.0),
        KeywordRule("engineers", 1.0),
    ],
    "Health": [
        KeywordRule("disease", 2.0),
        KeywordRule("ebola", 3.0),
        KeywordRule("hospital", 2.0),
        KeywordRule("medicine", 2.0),
        KeywordRule("vaccine", 2.0),
        KeywordRule("doctor", 1.5),
        KeywordRule("medical", 2.0),
        KeywordRule("outbreak", 2.5),
        KeywordRule("healthcare", 2.0),
        KeywordRule("cdc", 2.5),
        KeywordRule("mosquito", 2.0),
        KeywordRule("mosquitoes", 2.0),
        KeywordRule("wolbachia", 3.0),
    ],
    "Sports": [
        KeywordRule("cricket", 2.5),
        KeywordRule("football", 2.5),
        KeywordRule("ipl", 2.5),
        KeywordRule("fifa", 2.5),
        KeywordRule("olympic", 2.5),
        KeywordRule("olympics", 2.5),
        KeywordRule("athlete", 2.0),
        KeywordRule("tournament", 2.0),
        KeywordRule("match", 1.5),
        KeywordRule("rcb", 3.0),
        KeywordRule("rajat patidar", 3.0),
        KeywordRule("title win", 2.0),
    ],
    "Entertainment": [
        KeywordRule("actor", 2.0),
        KeywordRule("actress", 2.0),
        KeywordRule("movie", 2.0),
        KeywordRule("film", 2.0),
        KeywordRule("bollywood", 2.5),
        KeywordRule("celebrity", 2.0),
        KeywordRule("celebrities", 2.0),
        KeywordRule("singer", 2.0),
        KeywordRule("music", 1.5),
        KeywordRule("drama", 1.5),
        KeywordRule("rumors", 1.0),
        KeywordRule("shahid kapoor", 3.0),
        KeywordRule("kriti sanon", 3.0),
        KeywordRule("taylor swift", 3.0),
        KeywordRule("blake lively", 3.0),
        KeywordRule("kelce", 2.0),
    ],
    "Business": [
        KeywordRule("economy", 2.0),
        KeywordRule("stock market", 2.5),
        KeywordRule("stocks", 2.0),
        KeywordRule("company earnings", 2.5),
        KeywordRule("investment", 2.0),
        KeywordRule("finance", 2.0),
        KeywordRule("inflation", 2.0),
        KeywordRule("startup funding", 2.5),
        KeywordRule("revenue", 1.5),
        KeywordRule("bank", 1.5),
    ],
    "Education": [
        KeywordRule("school", 2.0),
        KeywordRule("university", 2.0),
        KeywordRule("college", 2.0),
        KeywordRule("cbse", 3.0),
        KeywordRule("exam", 2.0),
        KeywordRule("recruitment", 1.5),
        KeywordRule("student", 2.0),
        KeywordRule("education ministry", 2.5),
        KeywordRule("marking system", 2.0),
        KeywordRule("nsui", 2.0),
    ],
    "World": [
        KeywordRule("international affairs", 2.5),
        KeywordRule("foreign relations", 2.5),
        KeywordRule("global conflicts", 2.5),
        KeywordRule("diplomatic events", 2.5),
        KeywordRule("international", 1.5),
        KeywordRule("foreign", 1.5),
        KeywordRule("global", 1.5),
        KeywordRule("diplomatic", 2.0),
        KeywordRule("war", 2.0),
        KeywordRule("treaty", 2.0),
        KeywordRule("monsoon", 2.5),
        KeywordRule("weather", 2.0),
        KeywordRule("kerala", 1.0),
    ],
}

_CATEGORY_ORDER = {category: index for index, category in enumerate(ALLOWED_CATEGORIES)}


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    escaped = re.escape(keyword.lower()).replace(r"\ ", r"\s+")
    return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", re.IGNORECASE)


def _extract_tags(text: str, num_tags: int = 5) -> list[str]:
    """Extract top non-trivial words as tags."""
    if not text:
        return []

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
        "after",
        "over",
    }
    words = [
        word
        for word in re.findall(r"[a-zA-Z][a-zA-Z'-]{2,}", text.lower())
        if len(word) > 4 and word not in stopwords
    ]

    most_common = Counter(words).most_common(num_tags)
    return [word for word, _count in most_common]


def _score_categories(text: str) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores = {category: 0.0 for category in _CATEGORY_KEYWORDS}
    matched_keywords: dict[str, list[str]] = {
        category: [] for category in _CATEGORY_KEYWORDS
    }

    for category, rules in _CATEGORY_KEYWORDS.items():
        for rule in rules:
            if _keyword_pattern(rule.keyword).search(text):
                scores[category] += rule.weight
                matched_keywords[category].append(rule.keyword)

    return scores, matched_keywords


def _choose_category(scores: dict[str, float]) -> str:
    best_category = max(
        scores,
        key=lambda category: (scores[category], -_CATEGORY_ORDER[category]),
    )
    if scores[best_category] < MIN_CATEGORY_SCORE:
        return "General"
    return best_category


def categorize_article(article_dict: dict[str, Any]) -> dict[str, Any]:
    """
    Categorise an article using strict deterministic weighted keyword rules only.
    """
    out = dict(article_dict)

    title = out.get("title_en") or out.get("clean_title") or out.get("raw_title", "")
    summary = out.get("summary") or ""
    text = _normalize_text(f"{title} {summary}")

    scores, matched_keywords = _score_categories(text)
    category = _choose_category(scores)
    category_matches = matched_keywords.get(category, []) if category != "General" else []

    if category not in ALLOWED_CATEGORIES:
        category = "General"

    out["category"] = category
    out["tags"] = _extract_tags(text)

    logger.debug(
        "Deterministic categorization: headline=%r matched_keywords=%s "
        "category_scores=%s final_category=%s",
        title,
        {key: value for key, value in matched_keywords.items() if value},
        scores,
        category,
    )

    return out

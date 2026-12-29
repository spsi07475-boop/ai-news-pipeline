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
    "Geopolitics",
    "International Affairs",
    "Local Karnataka News",
    "Local Udupi News",
    "Local Mangalore News",
    "Politics",
    "State Politics",
    "National Politics",
    "Breaking News",
    "Technology",
    "Health",
    "Sports",
    "Business",
    "Education",
    "Entertainment",
    "World",
    "General",
]

MIN_CATEGORY_SCORE = 1.0


@dataclass(frozen=True)
class KeywordRule:
    keyword: str
    weight: float = 1.0


_CATEGORY_KEYWORDS: dict[str, list[KeywordRule]] = {
    "Geopolitics": [
        KeywordRule("geopolitics", 3.0),
        KeywordRule("foreign policy", 2.5),
        KeywordRule("diplomacy", 2.0),
        KeywordRule("un", 2.0),
        KeywordRule("nato", 2.5),
    ],
    "International Affairs": [
        KeywordRule("international", 2.0),
        KeywordRule("global conflicts", 2.5),
        KeywordRule("diplomatic events", 2.5),
        KeywordRule("world", 1.5),
        KeywordRule("foreign", 1.5),
        KeywordRule("treaty", 2.0),
    ],
    "Local Karnataka News": [
        KeywordRule("karnataka", 3.0),
        KeywordRule("bengaluru", 2.5),
        KeywordRule("bangalore", 2.5),
        KeywordRule("mysuru", 2.5),
        KeywordRule("kannada", 2.0),
    ],
    "Local Udupi News": [
        KeywordRule("udupi", 3.5),
        KeywordRule("manipal", 3.0),
        KeywordRule("malpe", 2.5),
        KeywordRule("kaup", 2.5),
        KeywordRule("kapu", 2.5),
        KeywordRule("kundapura", 3.0),
        KeywordRule("karkala", 2.5),
        KeywordRule("brahmavar", 2.5),
        KeywordRule("byndoor", 2.5),
        KeywordRule("hebri", 2.0),
        KeywordRule("padubidri", 2.5),
        KeywordRule("kollur", 2.5),
        KeywordRule("shiroor", 2.0),
        KeywordRule("parkala", 2.0),
        KeywordRule("ಉಡುಪಿ", 3.5),
        KeywordRule("ಮಣಿಪಾಲ", 3.0),
        KeywordRule("ಮಲ್ಪೆ", 2.5),
        KeywordRule("ಕಾಪು", 2.5),
        KeywordRule("ಕುಂದಾಪುರ", 3.0),
        KeywordRule("ಕಾರ್ಕಳ", 2.5),
        KeywordRule("ಬ್ರಹ್ಮಾವರ", 2.5),
        KeywordRule("ಬೈಂದೂರು", 2.5),
        KeywordRule("ಹೆಬ್ರಿ", 2.0),
        KeywordRule("ಪಡುಬಿದ್ರಿ", 2.5),
        KeywordRule("ಕೊಲ್ಲೂರು", 2.5),
    ],
    "Local Mangalore News": [
        KeywordRule("mangalore", 3.5),
        KeywordRule("mangaluru", 3.5),
        KeywordRule("dakshina kannada", 3.0),
        KeywordRule("karavali", 3.0),
        KeywordRule("coastal karnataka", 2.5),
        KeywordRule("ullal", 2.5),
        KeywordRule("puttur", 2.5),
        KeywordRule("bantwal", 2.5),
        KeywordRule("belthangady", 2.5),
        KeywordRule("beltangady", 2.5),
        KeywordRule("sullia", 2.5),
        KeywordRule("moodbidri", 2.5),
        KeywordRule("moodabidri", 2.5),
        KeywordRule("surathkal", 2.5),
        KeywordRule("mulki", 2.5),
        KeywordRule("kateel", 2.0),
        KeywordRule("dharmasthala", 2.5),
        KeywordRule("kukke", 2.0),
        KeywordRule("subrahmanya", 2.0),
        KeywordRule("subramanya", 2.0),
        KeywordRule("vittla", 2.0),
        KeywordRule("deralakatte", 2.0),
        KeywordRule("panambur", 2.0),
        KeywordRule("kasaragod", 2.0),
        KeywordRule("ಮಂಗಳೂರು", 3.5),
        KeywordRule("ದಕ್ಷಿಣ ಕನ್ನಡ", 3.0),
        KeywordRule("ಕರಾವಳಿ", 3.0),
        KeywordRule("ಉಳ್ಳಾಲ", 2.5),
        KeywordRule("ಪುತ್ತೂರು", 2.5),
        KeywordRule("ಬಂಟ್ವಾಳ", 2.5),
        KeywordRule("ಬೆಳ್ತಂಗಡಿ", 2.5),
        KeywordRule("ಸುಳ್ಯ", 2.5),
        KeywordRule("ಮೂಡುಬಿದಿರೆ", 2.5),
        KeywordRule("ಸುರತ್ಕಲ್", 2.5),
        KeywordRule("ಮುಲ್ಕಿ", 2.5),
        KeywordRule("ಕಟೀಲು", 2.0),
        KeywordRule("ಧರ್ಮಸ್ಥಳ", 2.5),
        KeywordRule("ಕುಕ್ಕೆ", 2.0),
    ],
    "State Politics": [
        KeywordRule("chief minister", 2.0),
        KeywordRule("vidhana soudha", 2.5),
        KeywordRule("state government", 2.0),
        KeywordRule("siddaramaiah", 2.5),
        KeywordRule("dk shivakumar", 2.5),
        KeywordRule("bommai", 2.5),
    ],
    "National Politics": [
        KeywordRule("prime minister", 2.0),
        KeywordRule("modi", 2.5),
        KeywordRule("parliament", 2.0),
        KeywordRule("lok sabha", 2.5),
        KeywordRule("rajya sabha", 2.5),
        KeywordRule("bjp", 2.0),
        KeywordRule("congress", 2.0),
        KeywordRule("supreme court", 2.0),
    ],
    "Politics": [
        KeywordRule("bjp", 2.0),
        KeywordRule("congress", 2.0),
        KeywordRule("tmc", 2.0),
        KeywordRule("nsui", 1.5),
        KeywordRule("rebels", 1.0),
        KeywordRule("protests", 1.5),
        KeywordRule("judges", 1.5),
        KeywordRule("supreme court", 2.0),
    ],
    "Breaking News": [
        KeywordRule("breaking", 3.0),
        KeywordRule("urgent", 2.5),
        KeywordRule("alert", 2.5),
        KeywordRule("flash", 2.0),
    ],
    "Technology": [
        KeywordRule("ai", 1.5),
        KeywordRule("microsoft", 2.0),
        KeywordRule("anthropic", 2.0),
        KeywordRule("claude", 2.0),
        KeywordRule("software", 2.0),
        KeywordRule("startup", 1.5),
        KeywordRule("cloud", 1.5),
        KeywordRule("cybersecurity", 2.0),
    ],
    "Health": [
        KeywordRule("disease", 2.0),
        KeywordRule("hospital", 2.0),
        KeywordRule("medicine", 2.0),
        KeywordRule("vaccine", 2.0),
        KeywordRule("outbreak", 2.5),
        KeywordRule("mosquito", 2.0),
        KeywordRule("mosquitoes", 2.0),
        KeywordRule("wolbachia", 3.0),
    ],
    "Sports": [
        KeywordRule("cricket", 2.5),
        KeywordRule("football", 2.5),
        KeywordRule("ipl", 2.5),
        KeywordRule("rcb", 2.5),
        KeywordRule("title win", 2.0),
        KeywordRule("olympics", 2.5),
        KeywordRule("tournament", 2.0),
    ],
    "Business": [
        KeywordRule("economy", 2.0),
        KeywordRule("stock market", 2.5),
        KeywordRule("investment", 2.0),
        KeywordRule("finance", 2.0),
        KeywordRule("inflation", 2.0),
    ],
    "Education": [
        KeywordRule("school", 2.0),
        KeywordRule("university", 2.0),
        KeywordRule("college", 2.0),
        KeywordRule("exam", 2.0),
        KeywordRule("student", 2.0),
        KeywordRule("cbse", 2.5),
        KeywordRule("marking system", 2.0),
        KeywordRule("delhi hc", 1.5),
    ],
    "Entertainment": [
        KeywordRule("shahid kapoor", 2.5),
        KeywordRule("kriti sanon", 2.5),
        KeywordRule("chemistry", 1.5),
        KeywordRule("kelce", 2.0),
        KeywordRule("blake lively", 2.5),
        KeywordRule("taylor swift", 2.5),
        KeywordRule("drama", 1.5),
        KeywordRule("rumors", 1.0),
    ],
    "World": [
        KeywordRule("monsoon", 2.0),
        KeywordRule("kerala", 1.5),
        KeywordRule("weather", 1.5),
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
        "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "with", "is", "after", "over",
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
    if category in {"National Politics", "State Politics"}:
        category = "Politics"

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

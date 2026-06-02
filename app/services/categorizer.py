"""
app/services/categorizer.py
Assigns a category and extracts tags from a news article.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.config import settings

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

RULE_CONFIDENCE_THRESHOLD = 0.35
AI_CONFIDENCE_THRESHOLD = 0.65


@dataclass(frozen=True)
class KeywordRule:
    keyword: str
    weight: float = 1.0


_CATEGORY_KEYWORDS: dict[str, list[KeywordRule]] = {
    "Politics": [
        KeywordRule("election"),
        KeywordRule("minister"),
        KeywordRule("bjp"),
        KeywordRule("congress"),
        KeywordRule("government"),
        KeywordRule("parliament"),
        KeywordRule("court"),
        KeywordRule("supreme court", 1.8),
        KeywordRule("chief minister", 1.8),
        KeywordRule("president"),
        KeywordRule("governor"),
        KeywordRule("policy"),
        KeywordRule("protest"),
        KeywordRule("political party", 1.8),
        KeywordRule("tmc"),
        KeywordRule("hc"),
        KeywordRule("high court", 1.6),
        KeywordRule("ed"),
    ],
    "Technology": [
        KeywordRule("ai"),
        KeywordRule("software"),
        KeywordRule("startup"),
        KeywordRule("microsoft"),
        KeywordRule("google"),
        KeywordRule("openai"),
        KeywordRule("meta"),
        KeywordRule("anthropic"),
        KeywordRule("cloud"),
        KeywordRule("cybersecurity"),
        KeywordRule("programming"),
        KeywordRule("smartphone"),
        KeywordRule("computer"),
        KeywordRule("internet"),
        KeywordRule("engineer"),
        KeywordRule("engineers"),
    ],
    "Health": [
        KeywordRule("disease"),
        KeywordRule("ebola"),
        KeywordRule("hospital"),
        KeywordRule("medicine"),
        KeywordRule("vaccine"),
        KeywordRule("doctor"),
        KeywordRule("medical"),
        KeywordRule("outbreak"),
        KeywordRule("healthcare"),
        KeywordRule("cdc"),
        KeywordRule("mosquito"),
        KeywordRule("mosquitoes"),
        KeywordRule("wolbachia"),
    ],
    "Sports": [
        KeywordRule("cricket"),
        KeywordRule("football"),
        KeywordRule("ipl"),
        KeywordRule("fifa"),
        KeywordRule("olympic"),
        KeywordRule("olympics"),
        KeywordRule("athlete"),
        KeywordRule("tournament"),
        KeywordRule("match"),
        KeywordRule("rcb", 1.5),
        KeywordRule("title win", 1.2),
    ],
    "Entertainment": [
        KeywordRule("actor"),
        KeywordRule("actress"),
        KeywordRule("movie"),
        KeywordRule("film"),
        KeywordRule("bollywood"),
        KeywordRule("celebrity"),
        KeywordRule("singer"),
        KeywordRule("music"),
        KeywordRule("shahid kapoor", 1.5),
        KeywordRule("kriti sanon", 1.5),
    ],
    "Business": [
        KeywordRule("economy"),
        KeywordRule("stock market", 1.5),
        KeywordRule("stocks"),
        KeywordRule("company earnings", 1.5),
        KeywordRule("investment"),
        KeywordRule("finance"),
        KeywordRule("inflation"),
        KeywordRule("startup funding", 1.5),
        KeywordRule("revenue"),
        KeywordRule("bank"),
    ],
    "Education": [
        KeywordRule("school"),
        KeywordRule("university"),
        KeywordRule("college"),
        KeywordRule("cbse", 1.8),
        KeywordRule("exam"),
        KeywordRule("recruitment"),
        KeywordRule("student"),
        KeywordRule("education ministry", 1.8),
        KeywordRule("marking system", 1.2),
        KeywordRule("nsui"),
    ],
    "World": [
        KeywordRule("international affairs", 1.8),
        KeywordRule("foreign relations", 1.8),
        KeywordRule("global conflicts", 1.8),
        KeywordRule("diplomatic events", 1.8),
        KeywordRule("international"),
        KeywordRule("foreign"),
        KeywordRule("global"),
        KeywordRule("diplomatic"),
        KeywordRule("war"),
        KeywordRule("treaty"),
        KeywordRule("monsoon"),
        KeywordRule("weather"),
        KeywordRule("kerala"),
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


def _rule_based_classification(text: str) -> tuple[str, list[str], float]:
    scores = {category: 0.0 for category in _CATEGORY_KEYWORDS}
    detected: dict[str, list[str]] = {category: [] for category in _CATEGORY_KEYWORDS}

    for category, rules in _CATEGORY_KEYWORDS.items():
        for rule in rules:
            if _keyword_pattern(rule.keyword).search(text):
                scores[category] += rule.weight
                detected[category].append(rule.keyword)

    best_category = max(
        scores,
        key=lambda category: (scores[category], -_CATEGORY_ORDER[category]),
    )
    best_score = scores[best_category]
    total_score = sum(scores.values())
    confidence = best_score / total_score if total_score else 0.0

    if best_score == 0 or confidence < RULE_CONFIDENCE_THRESHOLD:
        return "General", [], confidence

    return best_category, detected[best_category], confidence


def _parse_ai_response(content: str) -> tuple[str, float]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return content.strip().title(), 0.0

    category = str(payload.get("category", "")).strip().title()
    try:
        confidence = float(payload.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    return category, max(0.0, min(confidence, 1.0))


def _usable_ai_key(value: str) -> bool:
    return bool(value and not value.lower().startswith("your_"))


def _ai_classification(text: str) -> tuple[str, float]:
    has_openai_key = _usable_ai_key(settings.openai_api_key)
    has_gemma_key = _usable_ai_key(settings.gemma_api_key)
    if not has_openai_key and not has_gemma_key:
        return "General", 0.0

    try:
        from openai import OpenAI
    except ModuleNotFoundError:
        logger.debug("AI categorization skipped: openai package is not installed")
        return "General", 0.0

    try:
        if has_gemma_key and not has_openai_key:
            client = OpenAI(api_key=settings.gemma_api_key, base_url=settings.gemma_api_base)
            model = settings.gemma_model
        else:
            client = OpenAI(api_key=settings.openai_api_key)
            model = settings.openai_model

        response = client.chat.completions.create(
            model=model,
            temperature=0,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Classify the news article into exactly one category from this list: "
                        f"{', '.join(ALLOWED_CATEGORIES)}. "
                        "Return JSON only with keys category and confidence. "
                        "Use General when unsure."
                    ),
                },
                {"role": "user", "content": text[:4000]},
            ],
        )
        content = response.choices[0].message.content or ""
    except Exception as exc:
        logger.warning("AI categorization failed: %s", exc)
        return "General", 0.0

    category, confidence = _parse_ai_response(content)
    if category not in ALLOWED_CATEGORIES or confidence < AI_CONFIDENCE_THRESHOLD:
        return "General", confidence
    return category, confidence


def categorize_article(article_dict: dict[str, Any]) -> dict[str, Any]:
    """
    Categorise an article using deterministic rules first, then a constrained AI fallback.
    """
    out = dict(article_dict)

    title = out.get("title_en") or out.get("clean_title") or out.get("raw_title", "")
    summary = out.get("summary") or ""
    text = _normalize_text(f"{title} {summary}")

    category, detected_keywords, confidence = _rule_based_classification(text)
    source = "rules"

    if category == "General":
        ai_category, ai_confidence = _ai_classification(text)
        if ai_category != "General":
            category = ai_category
            confidence = ai_confidence
            source = "ai"

    if category not in ALLOWED_CATEGORIES:
        category = "General"

    out["category"] = category
    out["tags"] = _extract_tags(text)

    logger.info(
        "Categorized article",
        extra={
            "headline": title,
            "detected_keywords": detected_keywords,
            "confidence_score": round(confidence, 3),
            "final_category": category,
            "categorization_source": source,
        },
    )

    return out

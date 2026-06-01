"""
app/services/summarizer.py
─────────────────────────────────────────────────────────────────────
Summarisation service – produces a short, original English note.
Now supports Gemma via Groq/OpenAI compatible APIs.
"""

import logging
import re
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────
#  Local extractive summariser
# ─────────────────────────────────────────────────────────────────────

_STOPWORDS = frozenset(
    {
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
        "was",
        "are",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "will",
        "would",
        "could",
        "should",
        "may",
        "might",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "i",
        "we",
        "you",
        "he",
        "she",
        "they",
        "not",
        "no",
        "from",
        "by",
        "as",
        "into",
        "about",
        "after",
        "before",
        "up",
        "than",
        "so",
        "if",
    }
)


def _extractive_summarize(text: str, max_words: int) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    sentences = [s.strip() for s in sentences if len(s.split()) > 4]

    if not sentences:
        words = text.split()
        return " ".join(words[:max_words]) + ("…" if len(words) > max_words else "")

    word_freq: dict[str, int] = {}
    for sentence in sentences:
        for word in sentence.lower().split():
            w = re.sub(r"[^a-z]", "", word)
            if w and w not in _STOPWORDS:
                word_freq[w] = word_freq.get(w, 0) + 1

    max_freq = max(word_freq.values(), default=1)
    norm = {w: c / max_freq for w, c in word_freq.items()}

    scores = {
        s: sum(norm.get(re.sub(r"[^a-z]", "", w.lower()), 0) for w in s.split())
        for s in sentences
    }

    ranked = sorted(scores, key=scores.get, reverse=True)  # type: ignore[arg-type]

    summary_parts: list[str] = []
    word_count = 0
    for s in ranked:
        n = len(s.split())
        if word_count + n > max_words:
            continue
        summary_parts.append(s)
        word_count += n
        if word_count >= int(max_words * 0.8):
            break

    if not summary_parts:
        words = text.split()
        return " ".join(words[:max_words]) + "…"

    ordered = sorted(summary_parts, key=sentences.index)
    return " ".join(ordered).strip()


# ─────────────────────────────────────────────────────────────────────
#  API Summarisers (OpenAI & Gemma)
# ─────────────────────────────────────────────────────────────────────


def _api_summarize(text: str, max_words: int, provider: str) -> str:
    try:
        from openai import OpenAI

        if provider == "gemma":
            client = OpenAI(
                api_key=settings.gemma_api_key or "mock_key",
                base_url=settings.gemma_api_base,
            )
            model = settings.gemma_model
        else:
            client = OpenAI(api_key=settings.openai_api_key)
            model = settings.openai_model

        # If running a mock/local without real keys but the client requires them
        if provider == "gemma" and not settings.gemma_api_key:
            return _extractive_summarize(text, max_words)

        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Write a concise, original news note in English of no more than "
                        f"{max_words} words summarising the following article. "
                        "Do NOT copy sentences directly. Return ONLY the summary.\n\n"
                        f"Article:\n{text[:4000]}"
                    ),
                }
            ],
            temperature=0.5,
            max_tokens=max_words * 2,
        )
        return response.choices[0].message.content.strip()
    except Exception as exc:
        logger.warning(
            "%s summarisation failed: %s – falling back to local.",
            provider.title(),
            exc,
        )
        return _extractive_summarize(text, max_words)


# ─────────────────────────────────────────────────────────────────────
#  Quality Scoring
# ─────────────────────────────────────────────────────────────────────


def calculate_quality_score(content: str, summary: str, title: str) -> float:
    """
    Crude heuristic for quality scoring.
    In production, this could be a separate LLM prompt (e.g. evaluating factual consistency).
    """
    score = 40.0  # Base score

    # Content length metrics
    if content and len(content) > 500:
        score += 20.0
    elif content and len(content) > 200:
        score += 10.0

    # Summary length checks (not too short, not too long)
    if summary and 50 < len(summary) < 500:
        score += 20.0

    # Title checks
    if title and len(title) > 20 and not title.isupper():
        score += 10.0

    # Formatting
    if "\n\n" in (content or ""):
        score += 10.0  # Has paragraphs

    return min(100.0, score)


# ─────────────────────────────────────────────────────────────────────
#  Public interface
# ─────────────────────────────────────────────────────────────────────


def summarize_text(text: str, max_words: Optional[int] = None) -> tuple[str, str]:
    if not text or len(text.split()) < 10:
        return text, "passthrough"

    max_w = max_words or settings.summary_max_words
    provider = settings.summarizer_provider

    if provider in ("openai", "gemma"):
        return _api_summarize(text, max_w, provider), provider

    return _extractive_summarize(text, max_w), "local"


def process_ai_enrichment(article_dict: dict) -> dict:
    """
    Handles summarisation and quality scoring.
    """
    out = dict(article_dict)

    title = out.get("title_en") or out.get("clean_title") or out.get("raw_title", "")
    content = out.get("content_en") or out.get("clean_content") or ""

    if not content:
        out["summary"] = None
        out["quality_score"] = 0.0
        return out

    summary, provider = summarize_text(content)

    out["summary"] = summary
    out["quality_score"] = calculate_quality_score(content, summary, title)

    return out

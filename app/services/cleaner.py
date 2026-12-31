"""
app/services/cleaner.py
─────────────────────────────────────────────────────────────────────
Content cleaning and normalisation.

Steps
-----
1. Strip HTML tags (using html.parser – no heavy deps)
2. Decode HTML entities
3. Collapse whitespace
4. Remove control characters
5. Truncate to a configurable max length
"""

import html
import re
from html.parser import HTMLParser

# ─────────────────────────────────────────────────────────────────────
#  HTML stripper
# ─────────────────────────────────────────────────────────────────────


class _HTMLStripper(HTMLParser):
    """Pure-stdlib HTML → plain text converter."""

    # Tags whose content we discard entirely
    _SKIP_TAGS = {"script", "style", "noscript", "head", "meta", "link"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth: int = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag.lower() in self._SKIP_TAGS:
            self._skip_depth += 1
        # Block-level tags → add newline for readability
        if tag.lower() in {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


def strip_html(raw_html: str) -> str:
    """Return plain text from an HTML string."""
    if not raw_html:
        return ""
    stripper = _HTMLStripper()
    try:
        stripper.feed(raw_html)
        text = stripper.get_text()
    except Exception:
        # Malformed HTML – fall back to crude regex strip
        text = re.sub(r"<[^>]+>", " ", raw_html)
    return text


# ─────────────────────────────────────────────────────────────────────
#  Text normalisation
# ─────────────────────────────────────────────────────────────────────


def normalise_text(text: str, max_chars: int = 8000, *, decode_entities: bool = True) -> str:
    """
    Normalise plain text:
    - Optionally decode HTML entities (&amp; → &)
    - Remove control characters (except newline/tab)
    - Collapse excessive blank lines
    - Strip leading/trailing whitespace
    - Truncate to max_chars
    """
    if not text:
        return ""

    # Decode HTML entities only when caller hasn't already run HTMLParser(convert_charrefs=True).
    if decode_entities:
        text = html.unescape(text)

    # Remove control characters (keep \n \t \r)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)

    # Normalise Windows line endings
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Collapse 3+ consecutive blank lines to 2
    text = re.sub(r"\n{3,}", "\n\n", text)

    # Collapse excessive horizontal whitespace within lines
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(lines).strip()

    # Truncate
    if len(text) > max_chars:
        text = text[:max_chars] + "…"

    return text


# ─────────────────────────────────────────────────────────────────────
#  Public interface
# ─────────────────────────────────────────────────────────────────────


def clean_text(raw: str, max_chars: int = 8000) -> str:
    """Strip HTML then normalise text without multi-pass re-unescaping."""
    stripped = strip_html(raw or "")
    return normalise_text(stripped, max_chars=max_chars, decode_entities=False)


def clean_article(raw_dict: dict, max_chars: int = 8000) -> dict:
    """
    Given a raw article dict, return a copy with clean_title and
    clean_content fields added.
    """
    out = dict(raw_dict)
    out["clean_title"] = normalise_text(
        strip_html(raw_dict.get("raw_title", "")), max_chars=500, decode_entities=False
    )
    out["clean_content"] = clean_text(
        raw_dict.get("raw_content", "") or "", max_chars=max_chars
    )
    return out

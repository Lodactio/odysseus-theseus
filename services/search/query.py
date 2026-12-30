"""Query enhancement, entity extraction, and cache duration helpers."""

import re
import logging
from datetime import timedelta
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# Search cache lifetime for news and reference queries.
_NEWS_CACHE_MINUTES = 30
_REFERENCE_CACHE_HOURS = 24


# ----------------------------------------------------------------------
# Query processing helpers
# ----------------------------------------------------------------------
def _detect_question_type(query: str) -> Optional[str]:
    """Return the leading question word if present (who, what, when, where, why, how)."""
    if not isinstance(query, str):
        return None
    q = query.strip().lower()
    for word in ("who", "what", "when", "where", "why", "how"):
        # Require a whole-word match: a bare prefix mis-flags ordinary queries
        # like "whatsapp pricing" (-> what) or "however ..." (-> how), which
        # then get spurious boost terms OR-appended in enhance_query.
        if q == word or q.startswith(word + " "):
            return word
    return None


def _extract_entities(query: str) -> Dict[str, List[str]]:
    """Lightweight entity extraction: capitalized words and date patterns."""
    if not isinstance(query, str):
        return {"names": [], "dates": []}
    entities: Dict[str, List[str]] = {"names": [], "dates": []}
    qtype = _detect_question_type(query)
    cleaned = query
    if qtype:
        cleaned = re.sub(rf"^{qtype}\b", "", cleaned, flags=re.I).strip()
    # Unicode-aware capitalized-word (name) detection. The old [A-Z][a-zA-Z]+
    # class missed non-ASCII names like "İstanbul"/"Zürich" (dropped) and
    # "São" (shredded). Keep the ASCII behaviour — the word boundary already
    # excludes camelCase mid-word capitals — by requiring an all-alphabetic
    # token of length > 1 whose first character is uppercase.
    for token in re.findall(r"\b\w+\b", cleaned):
        if len(token) > 1 and token[0].isupper() and token.isalpha():
            entities["names"].append(token)
    for year in re.findall(r"\b(?:19|20)\d{2}\b", cleaned):
        entities["dates"].append(year)
    month_day_year = re.findall(
        r"\b(?:Jan|January|Feb|February|Mar|March|Apr|April|May|Jun|June|Jul|July|Aug|August|Sep|Sept|September|Oct|October|Nov|November|Dec|December)\s+\d{1,2},?\s*\d{4}\b",
        cleaned,
        flags=re.I,
    )
    entities["dates"].extend(month_day_year)
    return entities


def _split_multi_part(query: str) -> List[str]:
    """Split a query into sub-queries on common conjunctions."""
    if not isinstance(query, str):
        return []
    parts = re.split(r"\s+and\s+|\s+or\s+|;", query, flags=re.I)
    return [p.strip() for p in parts if p.strip()]


def _extract_site_filter(query: str) -> Tuple[str, Optional[str]]:
    """Detect a 'site:example.com' token. Returns (query_without_token, site_or_None)."""
    if not isinstance(query, str):
        return "", None
    match = re.search(r"\bsite:([^\s]+)", query, flags=re.I)
    if match:
        site = match.group(1)
        new_query = re.sub(r"\bsite:[^\s]+", "", query, flags=re.I).strip()
        return new_query, site
    return query, None


def _boost_entities_in_query(base_query: str, entities: Dict[str, List[str]]) -> str:
    """Append extracted entities to the query using OR to increase relevance."""
    parts = [base_query]
    if entities.get("names"):
        parts.append(" OR ".join(f'"{n}"' for n in entities["names"]))
    if entities.get("dates"):
        parts.append(" OR ".join(f'"{d}"' for d in entities["dates"]))
    return " ".join(parts)


_TIME_FILTER_MAP = {"day": "d", "week": "w", "month": "m", "year": "y"}


def enhance_query(original_query: str) -> Tuple[str, Optional[str]]:
    """Normalize whitespace and extract ``site:`` while preserving query semantics.

    Natural-language Boolean intent (``or`` / ``and``) and multi-word proper
    geographic or product names are preserved verbatim rather than rewritten
    into OR-boosted fragments or forced AND conjunctions.
    """
    if not isinstance(original_query, str):
        return "", None
    query_without_site, site = _extract_site_filter(original_query)
    normalized = re.sub(r"\s+", " ", query_without_site).strip()
    if site:
        final_query = f"{normalized} site:{site}".strip() if normalized else f"site:{site}"
        return final_query, site
    return normalized, None


def adapt_query_for_provider(
    query: str,
    provider: str = "",
    time_filter: Optional[str] = None,
) -> Dict[str, object]:
    """Adapt a query explicitly for a search provider while preserving intent.

    Returns both ``original_query`` and ``submitted_query`` so callers can log
    and audit any provider-specific syntax adaptation.
    """
    original = query if isinstance(query, str) else ""
    submitted, site = enhance_query(original)
    prov = str(provider or "").strip().lower()
    adapted = submitted != original.strip()
    reasons: List[str] = []
    if adapted:
        reasons.append("whitespace_or_site_normalization")

    if submitted and time_filter in _TIME_FILTER_MAP:
        if prov == "brave":
            # Brave accepts freshness as a dedicated API parameter; avoid
            # appending a duplicate after: operator to q.
            reasons.append("time_filter_via_provider_param")
        else:
            submitted = f"{submitted} after:{_TIME_FILTER_MAP[time_filter]}".strip()
            adapted = True
            reasons.append(f"time_filter_after_{_TIME_FILTER_MAP[time_filter]}")

    return {
        "original_query": original,
        "submitted_query": submitted,
        "provider": prov,
        "site": site,
        "adapted": adapted,
        "adaptation_reason": ";".join(reasons),
    }


def build_enhanced_query(query: str, time_filter: str = None) -> str:
    """Build a semantics-preserving search query with optional time filtering."""
    result = adapt_query_for_provider(query, provider="", time_filter=time_filter)
    submitted = str(result["submitted_query"])
    if result["adapted"]:
        logger.info("Query adapted: '%s' -> '%s' (%s)", query, submitted, result["adaptation_reason"])
    return submitted


# ----------------------------------------------------------------------
# Cache duration helpers
# ----------------------------------------------------------------------
def _is_news_query(query: str) -> bool:
    """Lightweight heuristic to decide if a query is news-oriented."""
    news_terms = {"news", "latest", "breaking", "today", "today's", "current", "updates", "happening"}
    if not isinstance(query, str):
        return False
    tokens = set(re.findall(r"\b\w+\b", query.lower()))
    return bool(tokens & news_terms)


def _cache_duration_for_query(query: str) -> timedelta:
    """News queries -> 30 minutes, reference queries -> 24 hours."""
    if _is_news_query(query):
        return timedelta(minutes=_NEWS_CACHE_MINUTES)
    return timedelta(hours=_REFERENCE_CACHE_HOURS)

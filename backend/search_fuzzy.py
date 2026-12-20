"""Lightweight, zero-dependency typo correction and fuzzy matching for news search."""

from __future__ import annotations

from collections import Counter
import re
from typing import Any

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Seed vocabulary so common news terms & names correct reliably even when the RSS cache is cold.
_COMMON_NEWS_VOCAB = frozenset({
    "india", "indian", "delhi", "mumbai", "bengaluru", "chennai", "kolkata", "hyderabad",
    "modi", "narendra", "rahul", "gandhi", "amit", "shah", "bjp", "congress", "parliament",
    "lok", "sabha", "rajya", "budget", "rupee", "sensex", "nifty", "rbi", "isro", "supreme",
    "court", "election", "elections", "government", "minister", "president", "politics",
    "political", "policy", "economy", "economic", "inflation", "tariff", "tariffs", "trade",
    "market", "markets", "stock", "stocks", "business", "finance", "startup", "startups",
    "company", "earnings", "bitcoin", "crypto", "banking", "bank", "banks",
    "technology", "artificial", "intelligence", "software", "hardware", "cybersecurity",
    "semiconductor", "quantum", "robotics", "smartphone", "apple", "google", "microsoft",
    "amazon", "meta", "nvidia", "openai", "tesla", "spacex", "samsung",
    "science", "research", "discovery", "space", "nasa", "physics", "biology", "medicine",
    "health", "healthcare", "vaccine", "cancer", "diabetes", "hospital", "mental",
    "climate", "environment", "energy", "renewable", "solar", "pollution", "wildlife",
    "education", "university", "school", "schools", "students", "exam", "exams",
    "cricket", "football", "soccer", "tennis", "olympics", "hockey", "formula", "world",
    "entertainment", "cinema", "bollywood", "hollywood", "movie", "movies", "music",
    "lifestyle", "travel", "food", "fashion", "wellness",
    "trump", "donald", "biden", "putin", "zelensky", "netanyahu", "macron", "starmer",
    "china", "russia", "ukraine", "israel", "palestine", "gaza", "iran", "pakistan",
    "bangladesh", "japan", "germany", "france", "britain", "canada", "australia",
    "brussels", "europe", "european", "united", "nations", "america", "american",
    "reuters", "hindu", "guardian", "ndtv", "express", "times", "mint", "cnbc",
})


def damerau_levenshtein(a: str, b: str, max_dist: int = 2) -> int:
    """Bounded optimal string alignment distance (counts adjacent transpositions as 1 edit)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la

    # Initialize DP rows for optimal string alignment distance
    prev2: list[int] | None = None
    prev1 = list(range(lb + 1))

    for i in range(1, la + 1):
        curr = [i] + [0] * lb
        row_min = i
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            cost = 0 if ca == cb else 1
            val = min(
                prev1[j] + 1,       # deletion
                curr[j - 1] + 1,    # insertion
                prev1[j - 1] + cost,  # substitution
            )
            if (
                prev2 is not None
                and i > 1
                and j > 1
                and ca == b[j - 2]
                and a[i - 2] == cb
            ):
                val = min(val, prev2[j - 2] + 1)  # adjacent transposition
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev2 = prev1
        prev1 = curr

    return prev1[lb]


def _max_edit_distance(token: str) -> int:
    length = len(token)
    if length <= 3:
        return 0
    if length <= 5:
        return 1
    return 2


def build_corpus_vocabulary(corpus_items: list[dict[str, Any]]) -> Counter[str]:
    """Build token frequency counts from currently cached articles + seed vocabulary."""
    counts: Counter[str] = Counter()
    for word in _COMMON_NEWS_VOCAB:
        counts[word] += 3

    for item in corpus_items:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or ""
        content = item.get("content") or ""
        for tok in _TOKEN_RE.findall(title.lower()):
            if len(tok) >= 3 and not tok.isdigit():
                counts[tok] += 3  # Title words carry stronger signal than snippet words
        for tok in _TOKEN_RE.findall(content[:300].lower()):
            if len(tok) >= 3 and not tok.isdigit():
                counts[tok] += 1
    return counts


def correct_search_token(
    token: str,
    vocab: Counter[str],
    *,
    corpus_only_freq: dict[str, int] | None = None,
) -> str:
    """Return the best spelling correction for a single query token, or the original token."""
    low = token.lower().strip()
    if len(low) <= 3 or not low.isalpha():
        return low

    # Never rewrite a token that already appears clearly in the live news corpus or seed list.
    if low in _COMMON_NEWS_VOCAB:
        return low
    if vocab.get(low, 0) >= 3:
        return low

    max_dist = _max_edit_distance(low)
    if max_dist <= 0:
        return low

    best_word = low
    best_rank: tuple[int, int, int, int] | None = None
    tok_len = len(low)

    for cand, freq in vocab.items():
        if cand == low or not cand.isalpha():
            continue
        if abs(len(cand) - tok_len) > max_dist:
            continue
        if freq < 2 and cand not in _COMMON_NEWS_VOCAB:
            continue
        # Avoid aggressive edits when the first character differs on short 4-5 letter tokens
        dist = damerau_levenshtein(low, cand, max_dist=max_dist)
        if dist == 0 or dist > max_dist:
            continue
        same_first = 1 if cand[0] == low[0] else 0
        if tok_len <= 5 and dist >= 1 and not same_first:
            continue
        if tok_len >= 6 and dist == 2 and not same_first:
            continue

        # Lower dist wins first, then same first letter, then higher frequency, then closer length
        rank = (dist, -same_first, -freq, abs(len(cand) - tok_len))
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_word = cand

    return best_word


def suggest_corrected_query(
    query: str,
    corpus_items: list[dict[str, Any]],
) -> str | None:
    """Return a typo-corrected query string if any token looks misspelled, else None."""
    cleaned = (query or "").strip()
    if not cleaned:
        return None
    words = cleaned.split()
    vocab = build_corpus_vocabulary(corpus_items)

    corrected_words: list[str] = []
    changed = False
    for raw_word in words:
        m = re.match(r"^([^a-zA-Z0-9]*)([a-zA-Z0-9]+)([^a-zA-Z0-9]*)$", raw_word)
        if not m:
            corrected_words.append(raw_word)
            continue
        prefix, core, suffix = m.groups()
        fixed = correct_search_token(core, vocab)
        if fixed != core.lower():
            changed = True
            corrected_words.append(f"{prefix}{fixed}{suffix}")
        else:
            corrected_words.append(raw_word)

    if not changed:
        return None
    suggestion = " ".join(corrected_words).strip()
    if suggestion.lower() == cleaned.lower():
        return None
    return suggestion


def fuzzy_token_matches_words(token: str, words: set[str]) -> bool:
    """Check if `token` matches any word in `words` exactly or within typo edit distance."""
    low = token.lower()
    if low in words:
        return True
    max_dist = _max_edit_distance(low)
    if max_dist <= 0:
        return False
    tok_len = len(low)
    for word in words:
        if abs(len(word) - tok_len) > max_dist:
            continue
        if word and word[0] != low[0] and tok_len <= 5:
            continue
        if damerau_levenshtein(low, word, max_dist=max_dist) <= max_dist:
            return True
    return False

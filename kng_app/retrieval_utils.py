"""Shared helpers for retrieval modes used by server and completion subprocess."""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Callable

from lightrag.utils import (
    deduplicate_and_diversify_chunks,
    generate_reference_list_from_chunks,
)


_RETRIEVAL_FREE_CHAT_PATTERNS = (
    # Greetings and lightweight conversational turns. Full-string matching is
    # intentional so a polite prefix such as "你好，请介绍某项制度" still
    # reaches the knowledge base.
    r"(?:你好|您好|嗨|哈喽|hello|hi|hey)(?:呀|啊|哦|哟|呢|么|吗)?",
    r"(?:早上好|上午好|中午好|下午好|晚上好|晚安)",
    r"(?:谢谢|多谢|感谢|辛苦了|再见|拜拜|bye|goodbye)(?:你|啦|了|啊|呀)?",
    # Assistant identity and capability questions.
    r"(?:请)?(?:简单)?(?:介绍一下|介绍下)(?:你|你自己|这个系统|本系统)",
    r"(?:你|这个系统|本系统)(?:到底)?是谁",
    r"你(?:的)?(?:名字|名称|称呼)(?:是)?什么",
    r"你叫(?:什么|啥)(?:名字)?",
    r"(?:你|这个系统|本系统)(?:能|可以|会)(?:帮我)?(?:做|干|处理)什么",
    r"(?:你|这个系统|本系统)(?:有|支持)(?:哪些|什么)(?:功能|能力)",
    r"(?:你|这个系统|本系统)的(?:功能|能力)(?:是)?什么",
    r"(?:怎么|如何)(?:使用|用)(?:你|这个系统|本系统)",
    r"(?:whoareyou|whatareyou|whatcanyoudo|howdoiuseyou)",
)
_RETRIEVAL_FREE_CHAT_RE = re.compile(
    "(?:" + "|".join(_RETRIEVAL_FREE_CHAT_PATTERNS) + ")",
    re.IGNORECASE,
)

_DEFAULT_EXACT_MATCH_THRESHOLD = 0.9


def _resolve_exact_match_threshold(value: float | None) -> float:
    if value is None:
        try:
            value = float(
                os.getenv(
                    "KNG_EXACT_MATCH_THRESHOLD",
                    str(_DEFAULT_EXACT_MATCH_THRESHOLD),
                )
            )
        except (TypeError, ValueError):
            value = _DEFAULT_EXACT_MATCH_THRESHOLD
    return max(0.0, min(1.0, float(value)))


def _normalize_fuzzy_match_text(value: object) -> tuple[str, list[int]]:
    """Normalize searchable characters while retaining source offsets."""
    text = str(value or "")
    normalized: list[str] = []
    source_offsets: list[int] = []
    for source_index, source_char in enumerate(text):
        for char in unicodedata.normalize("NFKC", source_char).casefold():
            if char.isalnum():
                normalized.append(char)
                source_offsets.append(source_index)
    return "".join(normalized), source_offsets


def _best_fuzzy_substring_match(
    phrase: str, content: str, match_threshold: float
) -> tuple[float, int, int]:
    """Return edit similarity and source span for the best content substring.

    The first dynamic-programming row is zeroed so text before the candidate
    substring is free. The last row therefore contains the edit distance from
    the complete query to every substring ending at each content position.
    """
    normalized_phrase, _ = _normalize_fuzzy_match_text(phrase)
    normalized_content, content_offsets = _normalize_fuzzy_match_text(content)
    if not normalized_phrase or not normalized_content:
        return 0.0, -1, 0

    literal_start = normalized_content.find(normalized_phrase)
    if literal_start >= 0:
        source_start = content_offsets[literal_start]
        source_end = content_offsets[literal_start + len(normalized_phrase) - 1] + 1
        return 1.0, source_start, max(1, source_end - source_start)

    phrase_length = len(normalized_phrase)
    content_length = len(normalized_content)
    allowed_edits = max(1, int((1.0 - match_threshold) * phrase_length) + 1)

    # BM25 has already established term overlap. Use shared n-grams to locate
    # a small number of likely spans instead of comparing against every
    # character in a long chunk.
    ngram_size = 3 if phrase_length >= 8 else 2 if phrase_length >= 4 else 1
    start_votes: dict[int, int] = {}
    for phrase_offset in range(phrase_length - ngram_size + 1):
        ngram = normalized_phrase[phrase_offset : phrase_offset + ngram_size]
        search_from = 0
        occurrences = 0
        while occurrences < 64:
            found = normalized_content.find(ngram, search_from)
            if found < 0:
                break
            proposed_start = max(0, found - phrase_offset)
            start_votes[proposed_start] = start_votes.get(proposed_start, 0) + 1
            search_from = found + 1
            occurrences += 1

    if not start_votes:
        return 0.0, -1, 0

    likely_starts = sorted(
        start_votes,
        key=lambda start: (-start_votes[start], start),
    )[:6]

    def _score_window(window: str) -> tuple[float, int, int] | None:
        window_length = len(window)
        previous_costs = [0] * (window_length + 1)
        previous_starts = list(range(window_length + 1))

        for phrase_index, phrase_char in enumerate(normalized_phrase, start=1):
            current_costs = [phrase_index] + [0] * window_length
            current_starts = [0] * (window_length + 1)
            for content_index, content_char in enumerate(window, start=1):
                options = (
                    (
                        previous_costs[content_index] + 1,
                        previous_starts[content_index],
                    ),
                    (
                        current_costs[content_index - 1] + 1,
                        current_starts[content_index - 1],
                    ),
                    (
                        previous_costs[content_index - 1]
                        + (phrase_char != content_char),
                        previous_starts[content_index - 1],
                    ),
                )
                cost, start = min(
                    options,
                    key=lambda item: (
                        item[0],
                        abs((content_index - item[1]) - phrase_index),
                        item[1],
                    ),
                )
                current_costs[content_index] = cost
                current_starts[content_index] = start
            previous_costs = current_costs
            previous_starts = current_starts

        window_best: tuple[float, int, int] | None = None
        for end in range(1, window_length + 1):
            start = previous_starts[end]
            span_length = max(1, end - start)
            similarity = 1.0 - previous_costs[end] / max(
                phrase_length, span_length
            )
            candidate = (similarity, start, end)
            if window_best is None or (
                similarity,
                -abs(span_length - phrase_length),
                -start,
            ) > (
                window_best[0],
                -abs((window_best[2] - window_best[1]) - phrase_length),
                -window_best[1],
            ):
                window_best = candidate
        return window_best

    best: tuple[float, int, int] | None = None
    for likely_start in likely_starts:
        window_start = max(0, likely_start - allowed_edits)
        window_end = min(
            content_length,
            likely_start + phrase_length + allowed_edits,
        )
        window_best = _score_window(normalized_content[window_start:window_end])
        if window_best is None:
            continue
        similarity, local_start, local_end = window_best
        candidate = (similarity, window_start + local_start, window_start + local_end)
        if best is None or (
            candidate[0],
            -abs((candidate[2] - candidate[1]) - phrase_length),
            -candidate[1],
        ) > (
            best[0],
            -abs((best[2] - best[1]) - phrase_length),
            -best[1],
        ):
            best = candidate

    if best is None:
        return 0.0, -1, 0
    similarity, normalized_start, normalized_end = best
    source_start = content_offsets[normalized_start]
    source_end = content_offsets[normalized_end - 1] + 1
    return similarity, source_start, max(1, source_end - source_start)


def is_retrieval_free_chat(message: object) -> bool:
    """Return True for high-confidence chat turns that need no knowledge lookup.

    This deliberately uses a narrow, deterministic full match. Ambiguous or
    compound questions remain retrieval-backed to favour recall over saving a
    cheap local/vector lookup.
    """
    text = unicodedata.normalize("NFKC", str(message or "")).strip().casefold()
    if not text or len(text) > 80:
        return False
    compact = re.sub(r"[\s，。！？!?、,.；;：:'\"“”‘’（）()~～]+", "", text)
    return bool(compact and _RETRIEVAL_FREE_CHAT_RE.fullmatch(compact))


def parse_retrieval_route(response: object) -> str:
    """Parse a router response, conservatively defaulting to retrieval."""
    text = str(response or "").strip()
    if not text:
        return "retrieve"

    # Accept the requested JSON format first, while tolerating fenced output.
    candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        import json

        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            route = str(parsed.get("route", "")).strip().casefold()
            if route in {"direct", "retrieve"}:
                return route
    except (TypeError, ValueError):
        pass

    # Some compatible models ignore JSON-only instructions. Only accept an
    # unambiguous standalone label; explanatory prose falls back to retrieval.
    label = re.sub(r"[^a-z]", "", candidate.casefold())
    return label if label in {"direct", "retrieve"} else "retrieve"


def normalize_chunk_content(content: object) -> str:
    """Normalize chunk text for duplicate detection without changing display text."""
    return re.sub(r"\s+", " ", str(content or "")).strip()


def is_file_path_excluded(
    file_path: object,
    excluded_keywords: list[str] | None = None,
    excluded_paths: list[str] | None = None,
) -> bool:
    """Check path exclusions consistently at API result boundaries."""
    normalized_path = str(file_path or "").replace("\\", "/").lstrip("/")
    if not normalized_path:
        return False
    normalized_excluded_paths = {
        str(path).replace("\\", "/").lstrip("/").casefold()
        for path in (excluded_paths or [])
    }
    if normalized_path.casefold() in normalized_excluded_paths:
        return True
    directory_names = normalized_path.split("/")[:-1]
    return any(
        keyword.casefold() in directory_name.casefold()
        for keyword in (excluded_keywords or [])
        if keyword
        for directory_name in directory_names
    )


def filter_and_deduplicate_chunks(
    chunks: list[dict],
    *,
    excluded_keywords: list[str] | None = None,
    excluded_paths: list[str] | None = None,
    max_chunks_per_file: int | None = 3,
) -> list[dict]:
    """Remove excluded sources and content-identical chunks, preserving rank order."""
    filtered: list[dict] = []
    for chunk in chunks:
        if not isinstance(chunk, dict) or is_file_path_excluded(
            chunk.get("file_path"), excluded_keywords, excluded_paths
        ):
            continue
        filtered.append(chunk)
    return deduplicate_and_diversify_chunks(
        filtered, max_chunks_per_file=max_chunks_per_file
    )


def sanitize_retrieval_data(
    data: dict,
    *,
    excluded_keywords: list[str] | None = None,
    excluded_paths: list[str] | None = None,
    max_chunks_per_file: int | None = 3,
) -> dict:
    """Apply source exclusions and content deduplication, then rebuild references."""
    sanitized = dict(data)
    chunks = filter_and_deduplicate_chunks(
        list(data.get("chunks") or []),
        excluded_keywords=excluded_keywords,
        excluded_paths=excluded_paths,
        max_chunks_per_file=max_chunks_per_file,
    )
    references, chunks = attach_chunk_references(chunks)
    sanitized["chunks"] = chunks
    sanitized["references"] = references
    return sanitized


_SCHOOL_SCOPE_HINT_RE = re.compile(
    r"(?:大学|学院|学校|中学|小学|研究院|教育局|孔子学院)"
)


def _normalize_school_scope_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s/\\_\-—–·.,，。:：;；、()（）【】\[\]{}<>《》\"'“”‘’]+", "", text)


def _school_scope_candidates_from_paths(chunks: list[dict]) -> list[str]:
    candidates: set[str] = set()
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        normalized_path = str(chunk.get("file_path") or "").replace("\\", "/")
        parts = [
            part.strip()
            for part in normalized_path.strip("/").split("/")[:-1]
            if part.strip()
        ]
        for part in parts:
            if len(part) < 3 or not _SCHOOL_SCOPE_HINT_RE.search(part):
                continue
            candidates.add(part)
    return sorted(candidates, key=lambda item: (-len(item), item.casefold()))


def infer_school_scopes_from_question(
    question: object,
    chunks: list[dict],
) -> list[str]:
    """Infer explicitly requested school scopes from indexed chunk paths.

    Natural-language questions such as "检索四川外国语大学的材料" must become a
    hard source constraint.  The candidate list comes only from already indexed
    directory names, so generic words in the question are not treated as scopes.
    """
    normalized_question = _normalize_school_scope_text(question)
    if not normalized_question:
        return []

    scopes: list[str] = []
    normalized_scopes: list[str] = []
    for candidate in _school_scope_candidates_from_paths(chunks):
        normalized_candidate = _normalize_school_scope_text(candidate)
        if not normalized_candidate or normalized_candidate not in normalized_question:
            continue
        # Prefer the most specific path component.  If a later shorter
        # candidate is contained in an accepted longer one, it adds no scope.
        if any(normalized_candidate in existing for existing in normalized_scopes):
            continue
        scopes.append(candidate)
        normalized_scopes.append(normalized_candidate)
    return scopes


def is_file_path_in_school_scope(file_path: object, school_scopes: list[str]) -> bool:
    if not school_scopes:
        return True
    normalized_path = str(file_path or "").replace("\\", "/").strip("/")
    if not normalized_path:
        return False
    parts = [part for part in normalized_path.split("/")[:-1] if part]
    normalized_parts = [_normalize_school_scope_text(part) for part in parts]
    for scope in school_scopes:
        normalized_scope = _normalize_school_scope_text(scope)
        if not normalized_scope:
            continue
        if any(
            normalized_scope in normalized_part or normalized_part in normalized_scope
            for normalized_part in normalized_parts
            if normalized_part
        ):
            return True
    return False


def filter_retrieval_data_by_school_scope(
    data: dict,
    question: object,
) -> tuple[dict, list[str]]:
    """Apply a final hard school filter to local retrieval chunks.

    Returns the filtered data and the matched school scopes.  When no explicit
    scope can be inferred, the original data is returned unchanged.
    """
    chunks = list(data.get("chunks") or [])
    school_scopes = infer_school_scopes_from_question(question, chunks)
    if not school_scopes:
        return data, []

    filtered_chunks = [
        chunk
        for chunk in chunks
        if isinstance(chunk, dict)
        and is_file_path_in_school_scope(chunk.get("file_path"), school_scopes)
    ]
    references, filtered_chunks = attach_chunk_references(filtered_chunks)

    def _filter_source_items(items: object) -> list[dict]:
        filtered: list[dict] = []
        for item in list(items or []):
            if not isinstance(item, dict):
                continue
            file_path = item.get("file_path")
            if file_path and is_file_path_in_school_scope(file_path, school_scopes):
                filtered.append(item)
        return filtered

    scoped = dict(data)
    scoped["chunks"] = filtered_chunks
    scoped["references"] = references
    scoped["entities"] = _filter_source_items(data.get("entities"))
    scoped["relationships"] = _filter_source_items(data.get("relationships"))
    return scoped, school_scopes


def _focused_match_excerpt(
    content: str,
    match_start: int,
    match_length: int,
    *,
    before: int = 240,
    after: int = 640,
) -> str:
    """Return a compact, match-centred excerpt that is still usable for navigation."""
    start = max(0, match_start - before)
    end = min(len(content), match_start + match_length + after)

    # Prefer paragraph boundaries when they are close to the requested window.
    if start:
        boundary = content.find("\n", start)
        if boundary != -1 and boundary < match_start:
            start = boundary + 1
    if end < len(content):
        boundary = content.rfind("\n", match_start + match_length, end)
        if boundary > match_start:
            end = boundary

    excerpt = content[start:end].strip()
    if start:
        excerpt = "…" + excerpt
    if end < len(content):
        excerpt += "…"
    return excerpt


def select_exact_chunks(
    chunks: list[dict],
    phrase: str,
    limit: int,
    candidate_predicate: Callable[[dict], bool] | None = None,
    match_threshold: float | None = None,
) -> list[dict]:
    """Select, rank and deduplicate chunks sufficiently matching the query text.

    BM25 is responsible for candidate recall. This second stage accepts literal
    containment immediately and otherwise uses character edit similarity so a
    small number of user typos do not turn a strong candidate into a false miss.
    Overlapping chunks and duplicate file copies are still collapsed.
    """
    phrase = phrase.strip()
    phrase_folded = phrase.casefold()
    if not phrase_folded:
        return []
    threshold = _resolve_exact_match_threshold(match_threshold)

    candidates: list[tuple[float, int, int, str, dict]] = []
    for order, chunk in enumerate(chunks):
        if candidate_predicate is not None and not candidate_predicate(chunk):
            continue
        content = str(chunk.get("content") or "")
        match_start = content.casefold().find(phrase_folded)
        match_length = len(phrase)
        match_score = 1.0
        match_type = "exact"
        if match_start < 0:
            match_score, match_start, match_length = _best_fuzzy_substring_match(
                phrase, content, threshold
            )
            match_type = "fuzzy"
            if match_start < 0 or match_score < threshold:
                continue
        chunk_copy = dict(chunk)
        chunk_id = chunk.get("__id__") or chunk.get("chunk_id") or chunk.get("id") or ""
        chunk_copy["chunk_id"] = chunk_id
        chunk_copy["_id"] = chunk_id
        chunk_copy["id"] = chunk_id
        chunk_copy["match_offset"] = match_start
        chunk_copy["match_score"] = round(match_score, 6)
        chunk_copy["match_type"] = match_type
        chunk_copy["_match_dedupe_key"] = re.sub(
            r"\s+",
            " ",
            content.casefold()[match_start : match_start + match_length + 160],
        ).strip()
        chunk_copy["content"] = _focused_match_excerpt(
            content, match_start, match_length
        )
        candidates.append(
            (-match_score, match_start, len(content), f"{order:09d}", chunk_copy)
        )

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    selected: list[dict] = []
    seen: set[str] = set()
    selected_paths: dict[str, str] = {}
    for _, _, _, _, chunk in candidates:
        file_path = str(chunk.get("file_path") or "").replace("\\", "/").lstrip("/")
        logical_file = os.path.basename(file_path).casefold() or file_path.casefold()
        normalized_path = file_path.casefold()
        selected_path = selected_paths.get(logical_file)
        if selected_path is not None and selected_path != normalized_path:
            continue

        dedupe_key = str(chunk.pop("_match_dedupe_key", ""))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        selected_paths.setdefault(logical_file, normalized_path)
        selected.append(chunk)
        if len(selected) >= max(1, limit):
            break
    return selected


def attach_chunk_references(chunks: list[dict]) -> tuple[list[dict], list[dict]]:
    """Attach stable file reference IDs to chunks and return their reference list."""
    return generate_reference_list_from_chunks(chunks)

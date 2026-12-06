"""Single-query rewriting for retrieval.

The rewriter improves one search query without performing query expansion.  It
is intentionally bypassed for exact retrieval, where every input character is
part of the match contract.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from lightrag.utils import logger


_NUMERIC_LITERAL_RE = re.compile(
    r"(?<!\w)\d+(?:[.\-/:]\d+)*(?:%|℃|°C|V|A|kW|mm|cm|m|年|月|日)?",
    re.IGNORECASE,
)
_MODEL_LITERAL_RE = re.compile(
    r"\b(?=[A-Za-z0-9_.\-/]*\d)[A-Za-z][A-Za-z0-9_.\-/]*\b"
)
_QUOTED_LITERAL_RE = re.compile(r"[\"“‘']([^\"”’']+)[\"”’']")


def _protected_literals(query: str) -> list[str]:
    """Return literals whose loss would materially change retrieval intent."""
    values = [match.group(0) for match in _NUMERIC_LITERAL_RE.finditer(query)]
    values.extend(match.group(0) for match in _MODEL_LITERAL_RE.finditer(query))
    values.extend(match.group(1).strip() for match in _QUOTED_LITERAL_RE.finditer(query))
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            result.append(value)
    return result


@dataclass(frozen=True)
class QueryRewriteResult:
    query: str
    need_graph: bool = False


def _parse_rewrite_result(raw_response: Any) -> QueryRewriteResult | None:
    """Parse one rewritten query plus a conservative graph-routing decision."""
    if not isinstance(raw_response, str) or not raw_response.strip():
        return None
    candidate = raw_response.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.I)
        candidate = re.sub(r"\s*```$", "", candidate).strip()

    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        # A normal answer must never be mistaken for a retrieval query.  The
        # rewrite contract is deliberately strict: only the JSON shape below
        # is accepted, and every other response falls back to the user input.
        return None

    if not isinstance(parsed, dict):
        return None
    value = parsed.get("query")
    if not isinstance(value, str) or not value.strip():
        return None
    need_graph = parsed.get("need_graph", False)
    return QueryRewriteResult(
        query=value.strip(),
        need_graph=need_graph if isinstance(need_graph, bool) else False,
    )


def _history_for_prompt(
    conversation_history: list[dict[str, str]] | None,
) -> list[dict[str, str]]:
    """Keep a bounded recent history for reference resolution."""
    bounded: list[dict[str, str]] = []
    for message in (conversation_history or [])[-6:]:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").strip().lower()
        content = str(message.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        bounded.append({"role": role, "content": content[:1200]})
    return bounded


async def rewrite_query_with_route(
    query: str,
    *,
    model_func,
    retrieval_mode: str = "semantic",
    conversation_history: list[dict[str, str]] | None = None,
) -> QueryRewriteResult:
    """Rewrite once and decide whether a graph evidence route is useful."""
    original = str(query or "").strip()
    if not original or str(retrieval_mode or "").lower() == "exact":
        return QueryRewriteResult(original, False)
    if not callable(model_func):
        return QueryRewriteResult(original, False)

    history = _history_for_prompt(conversation_history)
    prompt = f"""将用户问题改写成一条更适合知识库检索的查询。

要求：
1. 只输出一条查询，不得生成查询列表、备选表达或多个子问题；
2. 可以结合对话历史消除“它、这个、上述”等指代，并补全被省略的明确主体；
3. 保留原问题的意图、否定含义、专有名词、型号、数字、年份、单位和限定条件；
4. 可以规范口语、错序和冗余表达，但不得回答问题、引入新事实或扩展到邻近概念；
5. 如果原问题已经明确，允许原样返回；
6. 判断该问题是否需要查询知识图谱：只有涉及实体之间的负责、隶属、管理、合作、关联、影响、上下级或跨材料关系链时，need_graph 才为 true；普通事实、定义、要求、数字和原文内容查询为 false；
7. 只输出 JSON：{{"query": "改写后的单条查询", "need_graph": false}}。

最近对话：
{json.dumps(history, ensure_ascii=False)}

用户原始问题：
{original}"""

    try:
        response = await model_func(
            prompt,
            system_prompt=(
                "你是知识库检索查询改写与路由器，只输出一条查询和"
                "need_graph 布尔值的 JSON。"
            ),
            history_messages=[],
            stream=False,
            _priority=8,
        )
        parsed = _parse_rewrite_result(response)
        if not parsed or len(parsed.query) > max(1000, len(original) * 4):
            return QueryRewriteResult(original, False)

        rewritten_folded = parsed.query.casefold()
        missing_literals = [
            literal
            for literal in _protected_literals(original)
            if literal.casefold() not in rewritten_folded
        ]
        if missing_literals:
            logger.warning(
                "Query rewrite dropped protected literals %s; using original query",
                missing_literals,
            )
            return QueryRewriteResult(original, False)

        if parsed.query != original:
            logger.info(
                "Query rewritten for retrieval: %r -> %r", original, parsed.query
            )
        if parsed.need_graph:
            logger.info("Graph retrieval route selected for query: %r", parsed.query)
        return parsed
    except Exception as exc:
        logger.warning("Query rewrite failed; using original query: %s", exc)
        return QueryRewriteResult(original, False)


async def rewrite_query(
    query: str,
    *,
    model_func,
    retrieval_mode: str = "semantic",
    conversation_history: list[dict[str, str]] | None = None,
) -> str:
    """Backward-compatible wrapper returning only the rewritten query."""
    result = await rewrite_query_with_route(
        query,
        model_func=model_func,
        retrieval_mode=retrieval_mode,
        conversation_history=conversation_history,
    )
    return result.query


__all__ = ["QueryRewriteResult", "rewrite_query", "rewrite_query_with_route"]

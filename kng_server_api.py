import uuid
from dataclasses import replace
from contextlib import asynccontextmanager
from fastapi.responses import JSONResponse, StreamingResponse
from lightrag.utils import logger, compute_mdhash_id
from lightrag.operate import web_search_with_references
from lightrag.prompt import PROMPTS
import traceback
from fastapi import HTTPException
from fastapi import FastAPI, Request, WebSocket
from typing import Optional, Any, AsyncGenerator
from lightrag.base import DocStatus
from datetime import datetime, timezone
import time
import asyncio
import os
import posixpath
import sys
import re
import hashlib
import unicodedata
from openai import OpenAI
import json
import subprocess
import shutil
import tempfile
import signal
from pathlib import Path
from contextlib import contextmanager
from kng import kng, ScanProgress, FileProgress
from chat_db import get_chat_db
from auth_db import PasswordResetError, RegistrationInviteError, get_auth_db
from office_file_converter import canonical_material_filename
from query_rewrite import rewrite_query_with_route
from evaluation_prompt import (
    build_analysis_prompt,
    find_evaluation_rules_json,
    load_evaluation_rules_json,
)
from retrieval_utils import (
    attach_chunk_references,
    filter_retrieval_data_by_school_scope,
    is_retrieval_free_chat,
    normalize_chunk_content,
    sanitize_retrieval_data,
    select_exact_chunks,
)
from bm25_index import rebuild_bm25_index, search_bm25_chunks

# Define constants for the parsing script
current_dir = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(current_dir)  # kng_v1
KNG_SCRIPT = os.path.join(current_dir, "kng.py")
KNG_SCAN_SCRIPT = os.path.join(current_dir, "kng_scan.py")
DEFAULT_INTERNAL_CALLBACK_URL = "http://127.0.0.1:50000"

app_start_time = time.time()

# Global set to store active scan session_ids for callback validation
# Only stores session_id strings for validation, no need to store kng_instance or scan_manager
# because they are global singletons (one kng_instance, one ScanProcessManager)
_scan_sessions: set[str] = set()
# Lock for thread-safe session access
_session_lock = asyncio.Lock()

# Global dict for completion sessions: session_id -> asyncio.Queue
# Each queue receives callback items from the subprocess
_completion_sessions: dict[str, asyncio.Queue] = {}
_completion_session_lock = asyncio.Lock()

# Per-session uploaded file paths for bot Q&A cleanup
_bot_uploads: dict[str, list[str]] = {}


def _get_internal_callback_base_url() -> str:
    """Return the loopback URL used for server-to-subprocess callbacks.

    Callback traffic is internal to this service and must never inherit the
    public Host header from a browser request.  Deployments that bind the API
    to another local address or port can override the safe default through
    ``KNG_INTERNAL_CALLBACK_URL``.
    """
    configured_url = os.getenv("KNG_INTERNAL_CALLBACK_URL", "").strip()
    return (configured_url or DEFAULT_INTERNAL_CALLBACK_URL).rstrip("/")


def _strip_model_thinking(content: Any) -> Any:
    """Remove model-internal thinking blocks from user-visible assistant text."""
    if not isinstance(content, str) or not content:
        return content
    cleaned = re.sub(
        r"<(think|thought)>[\s\S]*?</\1>", "", content, flags=re.IGNORECASE
    )
    cleaned = re.sub(
        r"<(think|thought)>[\s\S]*$", "", cleaned, flags=re.IGNORECASE
    )
    cleaned = re.sub(r"</?(?:think|thought)>", "", cleaned, flags=re.IGNORECASE)
    return cleaned.lstrip()


def _strip_thinking_from_messages(messages: Any) -> Any:
    """Return message dictionaries with assistant thinking removed."""
    if not isinstance(messages, list):
        return messages
    sanitized = []
    for message in messages:
        if not isinstance(message, dict):
            sanitized.append(message)
            continue
        cleaned = dict(message)
        if cleaned.get("role") == "assistant":
            cleaned["content"] = _strip_model_thinking(cleaned.get("content"))
        sanitized.append(cleaned)
    return sanitized


def _normalize_index_file_path(file_path: Any) -> str:
    """Normalize persisted file metadata independently of the host OS.

    Knowledge-base files may be created on Windows and later copied to Linux.
    Always use forward slashes for comparisons so both ``dir\file`` and
    ``dir/file`` address the same indexed document.
    """
    normalized = str(file_path or "").strip().replace("\\", "/").lstrip("/")
    if not normalized:
        return ""
    normalized = posixpath.normpath(normalized)
    return "" if normalized == "." else normalized


def _index_file_basename(file_path: Any) -> str:
    """Return the basename of a cross-platform persisted file path."""
    return posixpath.basename(_normalize_index_file_path(file_path))


def _logical_material_key(file_path: Any) -> str:
    """Identify one material independently of its physical indicator directory.

    A school may copy the same material into several indicator directories.
    LightRAG de-duplicates those copies by content and therefore indexes only
    one physical path.  Use the school directory plus canonical filename as
    the stable identity so any copy can resolve to the indexed material
    without matching a same-named file from another school.
    """
    normalized = _normalize_index_file_path(file_path)
    if not normalized:
        return ""
    parts = normalized.split("/")
    school = (
        unicodedata.normalize("NFKC", parts[0]).strip().casefold()
        if len(parts) > 1
        else ""
    )
    filename = canonical_material_filename(parts[-1])
    return f"{school}/{filename}"


def _cleanup_stale_completion_dirs():
    """Clean up any leftover temp dirs from previous server runs."""
    import tempfile
    import glob as _glob
    tmp_base = tempfile.gettempdir()
    for d in _glob.glob(os.path.join(tmp_base, "kng_completion_*")):
        try:
            import shutil as _shutil
            _shutil.rmtree(d, ignore_errors=True)
            logger.info(f"Cleaned up stale temp dir: {d}")
        except Exception as e:
            logger.warning(f"Failed to clean up stale temp dir {d}: {e}")


def _is_in_directory_matching(file_path: str, keyword: str) -> bool:
    """Check whether a file path is inside a directory whose name contains keyword."""
    if not file_path:
        return False
    directory_names = file_path.replace("\\", "/").split("/")[:-1]
    return any(keyword.casefold() in name.casefold() for name in directory_names)


_INDICATOR_DIRECTORY_PATTERN = re.compile(
    r"^(\d+)\.(\d+)\.(\d+)\.(\d+)(?:-|$)"
)


def _normalize_indicator_label(value: Any) -> str:
    """Normalize workbook/rule hierarchy labels for authoritative matching."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^[一二三四五六七八九十]+、", "", text)
    text = re.sub(r"^\d+(?:\.\d+)*\s*", "", text)
    return re.sub(r"\s+", "", text).casefold()


def _standard_indicator_codes() -> tuple[
    dict[str, str],
    dict[tuple[str, str], str],
    dict[tuple[str, str, str], str],
]:
    """Load authoritative hierarchy codes from evaluation_rules.json."""
    rules_path = find_evaluation_rules_json(current_dir)
    if rules_path is None:
        return {}, {}, {}
    try:
        rules = load_evaluation_rules_json(rules_path)
    except Exception as error:
        logger.warning("Failed to load standard evaluation indicator codes: %s", error)
        return {}, {}, {}

    first_codes: dict[str, str] = {}
    second_codes: dict[tuple[str, str], str] = {}
    third_codes: dict[tuple[str, str, str], str] = {}
    for rule in rules:
        third_parts = rule.third_code.split(".")
        if len(third_parts) < 3:
            continue
        first_key = _normalize_indicator_label(rule.first_name)
        second_key = _normalize_indicator_label(rule.second_name)
        third_key = _normalize_indicator_label(rule.third_name)
        first_codes[first_key] = third_parts[0]
        second_codes[(first_key, second_key)] = ".".join(third_parts[:2])
        third_codes[(first_key, second_key, third_key)] = ".".join(
            third_parts[:3]
        )
    return first_codes, second_codes, third_codes


def _infer_indicator_code_maps(
    rows: list[dict],
    file_indicator_codes: dict[str, set[tuple[int, int, int, int]]],
) -> tuple[dict[str, str], dict[tuple[str, str], str], dict[tuple[str, str, str], str]]:
    """Infer hierarchy codes from the numbered directories containing each file."""
    from collections import Counter, defaultdict

    def text(row: dict, column: str) -> str:
        value = row.get(column)
        if value is None:
            return ""
        value_text = str(value).strip()
        return "" if value_text.casefold() == "nan" else value_text

    def winner(counter: Counter) -> str | None:
        if not counter:
            return None
        # Count first, then numeric code, so results are deterministic on ties.
        return min(counter, key=lambda code: (-counter[code], tuple(map(int, code.split(".")))))

    first_counts = defaultdict(Counter)
    prepared_rows = []
    for row in rows:
        first = text(row, "一级指标")
        second = text(row, "二级指标")
        third = text(row, "三级指标")
        file_key = canonical_material_filename(text(row, "文件名"))
        codes = file_indicator_codes.get(file_key, set())
        if not (first and second and third and codes):
            continue
        prepared_rows.append((first, second, third, codes))
        for code in codes:
            first_counts[first][str(code[0])] += 1

    first_codes = {
        name: code for name, counts in first_counts.items()
        if (code := winner(counts)) is not None
    }

    second_counts = defaultdict(Counter)
    for first, second, _, codes in prepared_rows:
        first_code = first_codes.get(first)
        for code in codes:
            if first_code == str(code[0]):
                second_counts[(first, second)][f"{code[0]}.{code[1]}"] += 1
    second_codes = {
        names: code for names, counts in second_counts.items()
        if (code := winner(counts)) is not None
    }

    third_counts = defaultdict(Counter)
    for first, second, third, codes in prepared_rows:
        second_code = second_codes.get((first, second))
        for code in codes:
            prefix = f"{code[0]}.{code[1]}"
            if second_code == prefix:
                third_counts[(first, second, third)][f"{prefix}.{code[2]}"] += 1
    third_codes = {
        names: code for names, counts in third_counts.items()
        if (code := winner(counts)) is not None
    }

    # A single material can legitimately support multiple evaluation points
    # and therefore appear in several numbered directories. Directory voting
    # is ambiguous in that case (for example the same plan document under
    # 1.1.1.1 and 1.1.2.1). Prefer the canonical evaluation-rule hierarchy and
    # retain the physical-directory inference only as a fallback for unknown
    # or custom indicators.
    standard_first, standard_second, standard_third = _standard_indicator_codes()
    for row in rows:
        first = text(row, "一级指标")
        second = text(row, "二级指标")
        third = text(row, "三级指标")
        if not (first and second and third):
            continue
        first_key = _normalize_indicator_label(first)
        second_key = _normalize_indicator_label(second)
        third_key = _normalize_indicator_label(third)
        if first_key in standard_first:
            first_codes[first] = standard_first[first_key]
        if (first_key, second_key) in standard_second:
            second_codes[(first, second)] = standard_second[
                (first_key, second_key)
            ]
        if (first_key, second_key, third_key) in standard_third:
            third_codes[(first, second, third)] = standard_third[
                (first_key, second_key, third_key)
            ]
    return first_codes, second_codes, third_codes


def _parse_expanded_queries(
    raw_response: Any, original_question: str, max_queries: int = 5
) -> list[str]:
    """Parse structured query expansion output while always preserving the original."""
    original = original_question.strip()
    if not original:
        return []
    queries = [original]
    if not isinstance(raw_response, str) or not raw_response.strip():
        return queries

    candidate_text = raw_response.strip()
    if candidate_text.startswith("```"):
        candidate_text = re.sub(r"^```(?:json)?\s*", "", candidate_text, flags=re.I)
        candidate_text = re.sub(r"\s*```$", "", candidate_text)

    parsed: Any = None
    try:
        parsed = json.loads(candidate_text)
    except json.JSONDecodeError:
        try:
            from json_repair import loads as repair_json_loads
            parsed = repair_json_loads(candidate_text)
        except Exception:
            return queries

    if isinstance(parsed, dict):
        candidates = parsed.get("queries", [])
    elif isinstance(parsed, list):
        candidates = parsed
    else:
        candidates = []

    seen = {original.casefold()}
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        value = candidate.strip()
        if not value or len(value) > 240 or value.casefold() in seen:
            continue
        seen.add(value.casefold())
        queries.append(value)
        if len(queries) >= max(1, max_queries):
            break
    return queries


def _merge_expanded_query_data(
    query_results: list[Any],
    *,
    top_k: int,
    chunk_top_k: int,
    route_weights: list[float] | tuple[float, ...] | None = None,
) -> dict[str, list[dict]]:
    """Fuse multiple ranked retrieval results using weighted reciprocal rank."""
    categories = ("entities", "relationships", "chunks", "references")
    stores: dict[str, dict[str, dict[str, Any]]] = {
        category: {} for category in categories
    }

    def item_key(category: str, item: dict) -> str:
        if category == "entities":
            return str(item.get("entity_name") or item.get("id") or "")
        if category == "relationships":
            return "|".join(
                [
                    str(item.get("src_id") or ""),
                    str(item.get("tgt_id") or ""),
                    str(item.get("description") or ""),
                ]
            )
        if category == "chunks":
            content = normalize_chunk_content(item.get("content"))
            if content:
                return hashlib.sha256(content.encode("utf-8")).hexdigest()
            return str(item.get("chunk_id") or item.get("_id") or item.get("id") or "")
        return str(item.get("reference_id") or item.get("file_path") or "")

    for query_index, result in enumerate(query_results):
        if isinstance(result, BaseException) or not isinstance(result, dict):
            continue
        data = result.get("data", {})
        if not isinstance(data, dict):
            continue
        if route_weights is not None and query_index < len(route_weights):
            query_weight = max(0.0, float(route_weights[query_index]))
        else:
            # Keep the existing expanded-retrieval weighting unless callers
            # explicitly describe independent retrieval routes.
            query_weight = 1.5 if query_index == 0 else 1.0
        for category in categories:
            items = data.get(category, [])
            if not isinstance(items, list):
                continue
            for rank, item in enumerate(items, start=1):
                if not isinstance(item, dict):
                    continue
                key = item_key(category, item)
                if not key:
                    continue
                score = query_weight / (60 + rank)
                existing = stores[category].get(key)
                if existing is None:
                    stores[category][key] = {
                        "item": dict(item),
                        "score": score,
                    }
                else:
                    existing["score"] += score
                    for field, value in item.items():
                        if value and not existing["item"].get(field):
                            existing["item"][field] = value

    limits = {
        "entities": max(1, top_k),
        "relationships": max(1, top_k),
        "chunks": max(1, chunk_top_k),
        "references": max(1, top_k + chunk_top_k),
    }
    merged: dict[str, list[dict]] = {}
    for category in categories:
        ranked = sorted(
            stores[category].values(),
            key=lambda value: value["score"],
            reverse=True,
        )
        merged[category] = [
            value["item"] for value in ranked[:limits[category]]
        ]
    return merged


def _preserve_baseline_chunks(
    baseline_chunks: list[dict],
    ranked_chunks: list[dict],
    limit: int,
) -> list[dict]:
    """Keep semantic-mode chunks and append unique expanded-query results.

    Expanded retrieval is additive by design: it may discover more chunks, but
    it must never discard chunks already returned for the original question.
    """
    selected: list[dict] = []
    seen: set[str] = set()

    def key_for(chunk: dict) -> str:
        chunk_id = str(
            chunk.get("chunk_id")
            or chunk.get("_id")
            or chunk.get("id")
            or chunk.get("__id__")
            or ""
        )
        if chunk_id:
            return f"id:{chunk_id}"
        content = normalize_chunk_content(chunk.get("content"))
        return f"content:{hashlib.sha256(content.encode('utf-8')).hexdigest()}"

    for chunk in [*baseline_chunks, *ranked_chunks]:
        if not isinstance(chunk, dict):
            continue
        key = key_for(chunk)
        if key in seen:
            continue
        seen.add(key)
        selected.append(chunk)
        if len(selected) >= max(1, limit):
            break
    return selected


async def _retrieve_graph_route(
    lightrag_instance,
    query: str,
    query_param,
    *,
    candidate_limit: int,
) -> dict:
    """Retrieve graph-derived evidence without vector recall or reranking."""
    graph_param = replace(
        query_param,
        mode="hybrid",
        knowledge_source="kg",
        stream=False,
        enable_rerank=False,
        chunk_top_k=max(1, candidate_limit),
    )
    try:
        result = await lightrag_instance.aquery_data(query, param=graph_param)
        if isinstance(result, dict):
            return result
    except Exception as exc:
        logger.warning("Graph evidence retrieval failed; continuing without it: %s", exc)
    return {"status": "failure", "data": {}}


async def _retrieve_bm25_route(
    lightrag_instance,
    query: str,
    *,
    candidate_limit: int,
    candidate_predicate=None,
) -> dict:
    """Retrieve keyword evidence in the same shape as LightRAG query data."""
    try:
        chunks = await search_bm25_chunks(
            lightrag_instance,
            query,
            top_k=max(1, candidate_limit),
            candidate_predicate=candidate_predicate,
        )
        return {
            "status": "success",
            "data": {
                "entities": [],
                "relationships": [],
                "chunks": chunks,
                "references": [],
            },
        }
    except Exception as exc:
        logger.warning("BM25 keyword retrieval failed; continuing without it: %s", exc)
        return {"status": "failure", "data": {}}


async def _route_chat_retrieval(
    question: str,
    *,
    knowledge_source: str,
    retrieval_mode: str,
    model_func,
) -> str:
    """Skip retrieval only for narrow, deterministic conversational patterns.

    Model classification is intentionally disabled for now because equivalent
    requests could receive different routes. Everything outside the explicit
    small-talk allowlist takes the retrieval path.
    """
    if is_retrieval_free_chat(question):
        return "direct"
    return "retrieve"


def _web_only_retrieval_data(data: dict) -> dict:
    """Strip any local material accidentally returned for a web-only query."""
    return {
        "entities": [],
        "relationships": [],
        "chunks": [],
        "references": [
            reference
            for reference in list(data.get("references") or [])
            if isinstance(reference, dict) and reference.get("type") == "web"
        ],
    }


class ScanProcessManager:
    """Manages the external scan process and progress tracking"""

    def __init__(self, kng_instance: kng):
        self.kng_instance = kng_instance
        self.scan_process = None  # asyncio.subprocess.Process
        self.scan_task = None
        self.is_scanning = False
        self.is_reloading = False
        self.embedded_vectors_suspended = False
        self.scan_start_time = 0.0
        self.scan_error = None
        self.session_id = None
        self._cancel_requested = False
        self._scan_completed = False  # Prevents progress callbacks from overwriting 100%
        self._state_lock = asyncio.Lock()  # Lock for atomic state changes
        # Independent progress tracking - not directly modifying kng_instance.scan_progress
        self.scan_progress = ScanProgress()
        self._progress_lock = asyncio.Lock()  # Lock for progress updates

    def init_from_saved_status(self):
        """Initialize scan_progress from kng_instance's saved status (after load_status)."""
        src = self.kng_instance.scan_progress
        dst = self.scan_progress
        dst.total_files = src.total_files
        dst.processed_files = src.processed_files
        dst.failed_files = src.failed_files
        dst.current_file = src.current_file
        dst.overall_progress = src.overall_progress
        dst.current_file_stage = src.current_file_stage
        dst.current_file_stage_progress = src.current_file_stage_progress
        dst.all_files = list(src.all_files)
        dst.file_progress = dict(src.file_progress)

    def _get_env_config(self) -> dict:
        """Get environment configuration for scan process"""
        env = dict(os.environ)

        # Get model parameters from kng_instance
        llm_params = self.kng_instance._get_llm_model_params()
        vision_params = self.kng_instance._get_vision_model_params()
        embedding_params = self.kng_instance._get_embedding_params()
        rerank_params = self.kng_instance._get_rerank_params()

        env.update({
            # Separate API keys for each model type
            "KNG_LLM_API_KEY": llm_params.get("api_key") or "",
            "KNG_EMBED_API_KEY": embedding_params.get("api_key") or "",
            "KNG_VLM_API_KEY": vision_params.get("api_key") or "",
            "KNG_RERANK_API_KEY": rerank_params.get("api_key") or "",
            # Legacy single API key for backward compatibility
            "KNG_OPENAI_API_KEY": llm_params.get("api_key") or "",
            # Separate base URLs for each model type
            "KNG_LLM_BASE_URL": llm_params.get("base_url") or "",
            "KNG_EMBED_BASE_URL": embedding_params.get("base_url") or "",
            "KNG_VLM_BASE_URL": vision_params.get("base_url") or "",
            "KNG_RERANK_BASE_URL": rerank_params.get("base_url") or "",
            # Legacy single base URL for backward compatibility
            "KNG_BASE_URL": llm_params.get("base_url") or "",
            # Model names
            "KNG_LLM_MODEL_NAME": self.kng_instance.llm_model_name or "",
            "KNG_EMBED_MODEL_NAME": self.kng_instance.embed_model_name or "",
            "KNG_VLM_MODEL_NAME": self.kng_instance.vlm_model_name or "",
            "KNG_RERANK_MODEL_NAME": self.kng_instance.rerank_model_name or "",
            # MinerU API URL for remote parsing
            "MINERU_API_URL": self.kng_instance.mineru_api_url or "",
            # Docling API URL for remote parsing
            "DOCLING_API_URL": self.kng_instance.docling_api_url or "",
            # Token limit parameters
            "KNG_LLM_MAX_TOKENS": str(llm_params.get("max_tokens") or 0),
            "KNG_VLM_MAX_TOKENS": str(vision_params.get("max_tokens") or 0),
            "KNG_EMBED_MAX_TOKEN_SIZE": str(embedding_params.get("max_token_size") or 8192),
        })

        project_root = Path(__file__).parent
        local_mineru_config = project_root / "mineru.json"
        if local_mineru_config.exists() and not env.get("MINERU_TOOLS_CONFIG_JSON"):
            env["MINERU_TOOLS_CONFIG_JSON"] = str(local_mineru_config)
            logger.info(f"Set MINERU_TOOLS_CONFIG_JSON to {local_mineru_config}")

        return env

    async def _on_scan_complete(self, data: dict):
        """Handle scan completion"""
        logger.info(f"Scan completed: {data}")
        # The callback is sent after persistence, but the child process has not
        # necessarily exited yet.  Keep the handle and scanning state until the
        # output reader has waited for the child; otherwise the server can
        # reload or accept mutations while the scan is still finalizing.
        self._scan_completed = True

    async def _cleanup_session(self, session_id: str):
        """Cleanup session_id from global sessions"""
        async with _session_lock:
            _scan_sessions.discard(session_id)
            logger.info(f"Removed scan session: {session_id}")
    
    async def _on_scan_error(self, data: dict):
        """Handle scan error"""
        error_msg = data.get("message", "Unknown error")
        error_type = data.get("type", "unknown")
        logger.error(f"Scan error ({error_type}): {error_msg}")

        error_detail = f"{error_type}: {error_msg}"
        self.scan_error = error_detail
        self.kng_instance.last_scan_error = error_detail
        # Keep process ownership until _read_scan_output observes its exit.
    
    async def _release_embedded_vectors(self) -> None:
        if not (
            os.getenv("KNG_VECTOR_STORAGE") == "QdrantVectorDBStorage"
            and os.getenv("QDRANT_PATH", "").strip()
        ):
            return

        self.embedded_vectors_suspended = True
        write_lock = self.kng_instance.rwlocker.gen_wlock()
        while not write_lock.acquire(blocking=False):
            await asyncio.sleep(0.05)
        try:
            rag = self.kng_instance.rag
            if rag and rag.lightrag:
                for storage in (
                    rag.lightrag.entities_vdb,
                    rag.lightrag.relationships_vdb,
                    rag.lightrag.chunks_vdb,
                ):
                    await storage.finalize()
        finally:
            write_lock.release()

    async def _reinitialize_kng_instance(self) -> bool:
        """Reload persisted scan data without blocking the asyncio event loop."""
        write_lock = self.kng_instance.rwlocker.gen_wlock()
        lock_acquired = False
        self.is_reloading = True
        try:
            logger.info("Reinitializing kng_instance after scan completion...")
            # readerwriterlock.acquire() is synchronous. Calling its blocking
            # form on the event-loop thread deadlocks whenever an in-flight
            # async preview/query still owns a read lock: that coroutine needs
            # the same event loop to finish and release the lock. Poll the
            # non-blocking form instead so requests, cancellation and Ctrl+C
            # remain responsive while existing readers drain.
            while not write_lock.acquire(blocking=False):
                await asyncio.sleep(0.05)
            lock_acquired = True

            # The scan runs in another process and may have replaced every
            # storage file.  Merely dropping the RAG object is insufficient:
            # LightRAG's process-local namespace registry would otherwise hand
            # the new object the stale pre-scan dictionaries.
            self.kng_instance.rag = None
            await self.kng_instance._clear_lightrag_memory_for_reload()
            await self.kng_instance.init(is_lock=False)
            self.embedded_vectors_suspended = False
            logger.info("kng_instance reinitialized successfully")
            return True
        except Exception as e:
            logger.error(f"Error reinitializing kng_instance: {e}")
            logger.error(traceback.format_exc())
            return False
        finally:
            if lock_acquired:
                write_lock.release()
            self.is_reloading = False

    async def start_scan(self, is_force: bool = False, callback_url: str = None, skip_entity_extraction: bool = False, enable_image: bool = True, enable_table: bool = True, enable_equation: bool = True, parser: str = None, mineru_api_url: str = None, docling_api_url: str = None):
        """Start scan process in background using subprocess with thread pool"""
        async with self._state_lock:
            if self.is_scanning or self.is_reloading:
                logger.info("Scan or storage reload already in progress")
                return False

            logger.info(f"Starting scan, setting is_scanning=True, kng_instance.scanning=True")
            self.is_scanning = True
            self._cancel_requested = False
            self._scan_completed = False
            self.scan_start_time = time.time()
            self.kng_instance.scanning = True
            self.kng_instance.last_scan_start_time = self.scan_start_time
            self.kng_instance.last_scan_error = None  # Clear previous error on new scan
            self.scan_error = None

            # Persist scan config for auto-resume after restart
            # Fallback to kng_instance values for params that weren't explicitly provided
            self.kng_instance._last_scan_config = {
                "enable_image": enable_image,
                "enable_table": enable_table,
                "enable_equation": enable_equation,
                "parser": parser if parser is not None else self.kng_instance.parser,
                "mineru_api_url": mineru_api_url if mineru_api_url is not None else self.kng_instance.mineru_api_url,
                "docling_api_url": docling_api_url if docling_api_url is not None else self.kng_instance.docling_api_url,
                "skip_entity_extraction": skip_entity_extraction,
                "is_force": is_force,
            }
            self.kng_instance.save_status()

            self.session_id = f"scan_{int(time.time() * 1000)}_{os.urandom(4).hex()}"

            # Register session_id in global sessions for callback validation
            # kng_instance and scan_manager are global singletons, no need to store them
            async with _session_lock:
                _scan_sessions.add(self.session_id)
            logger.info(f"Registered scan session: {self.session_id}")

            # Build command with only essential parameters
            # All model configuration is passed via environment variables
            cmd = [
                sys.executable,
                KNG_SCAN_SCRIPT,
                self.kng_instance.input_dir,
                "--data-dir", self.kng_instance.data_dir,
            ]

            if is_force:
                cmd.append("--is-force")
            if not enable_image:
                cmd.append("--no-image")
            if not enable_table:
                cmd.append("--no-table")
            if not enable_equation:
                cmd.append("--no-equation")
            if parser:
                cmd.extend(["--parser", parser])
            if mineru_api_url:
                cmd.extend(["--mineru-api-url", mineru_api_url])
            if docling_api_url:
                cmd.extend(["--docling-api-url", docling_api_url])
            if skip_entity_extraction:
                cmd.append("--skip-entity-extraction")
            if callback_url:
                cmd.extend(["--callback-url", callback_url])
            if self.session_id:
                cmd.extend(["--session-id", self.session_id])
            if self.kng_instance.exclude_patterns:
                cmd.append("--exclude-patterns")
                cmd.extend(self.kng_instance.exclude_patterns)

            logger.info(f"Starting scan process: {' '.join(cmd)}")
            logger.info(f"Scan process environment: KNG_LLM_BASE_URL={self.kng_instance._get_llm_model_params().get('base_url')}, "
                       f"KNG_EMBED_BASE_URL={self.kng_instance._get_embedding_params().get('base_url')}, "
                       f"KNG_VLM_BASE_URL={self.kng_instance._get_vision_model_params().get('base_url')}")

        # Start subprocess in a thread pool to avoid blocking the event loop
        try:
            await self._release_embedded_vectors()
            scan_env = self._get_env_config()
            scan_env["KNG_SCAN_SUBPROCESS"] = "1"
            popen_kwargs = dict(
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=scan_env,
                cwd=current_dir,
            )
            if sys.platform == 'win32':
                # CREATE_NEW_PROCESS_GROUP makes the child a new process group on Windows
                popen_kwargs['creationflags'] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
            else:
                # start_new_session creates a new session/process group on POSIX
                popen_kwargs['start_new_session'] = True

            # Use subprocess.Popen in a thread pool executor
            loop = asyncio.get_event_loop()
            self.scan_process = await loop.run_in_executor(
                None,
                lambda: subprocess.Popen(cmd, **popen_kwargs)
            )
            logger.info(f"Scan process started with PID {self.scan_process.pid}")

            # Start a background task to read output and wait for completion
            self.scan_task = asyncio.create_task(self._read_scan_output())

        except Exception as e:
            if self.embedded_vectors_suspended:
                await self._reinitialize_kng_instance()
            async with self._state_lock:
                if not self._cancel_requested:
                    logger.error(f"Error during scan process: {e}")
                    self.scan_error = str(e)
                    self.kng_instance.last_scan_error = str(e)
                    self.is_scanning = False
                    self.kng_instance.scanning = False
                    self.kng_instance.last_scan_end_time = time.time()
                    self.kng_instance.save_status()

            # Cleanup session from global sessions (if session was registered before failure)
            if self.session_id:
                asyncio.create_task(self._cleanup_session(self.session_id))

        return True

    async def _read_scan_output(self):
        """Background task to read scan process output and wait for completion"""
        MAX_LOG_LINE_LENGTH = 8192  # 8KB limit
        process_exited = False
        process_succeeded = False

        try:
            # Read output line by line in a non-blocking way
            while True:
                if self._cancel_requested:
                    break

                # Check if process is still available
                async with self._state_lock:
                    process = self.scan_process
                    if process is None:
                        logger.info("Scan process is None, stopping output reading")
                        break

                # Use run_in_executor to avoid blocking the event loop
                loop = asyncio.get_event_loop()
                line = await loop.run_in_executor(
                    None,
                    lambda: process.stdout.readline()
                )

                if not line:
                    break

                line_decoded = line.decode('utf-8', errors='replace').strip()
                if line_decoded:
                    # Truncate very long lines to avoid logging errors
                    if len(line_decoded) > MAX_LOG_LINE_LENGTH:
                        line_decoded = line_decoded[:MAX_LOG_LINE_LENGTH] + f"... [truncated, total length: {len(line_decoded)} chars]"
                    logger.info(f"[SCAN] {line_decoded}")

            # Wait for process to complete
            async with self._state_lock:
                process = self.scan_process

            if process is not None:
                loop = asyncio.get_event_loop()
                returncode = await loop.run_in_executor(
                    None,
                    lambda: process.wait()
                )
                process_exited = True
                process_succeeded = returncode == 0
                logger.info(f"Scan process exited with code {returncode}")
            else:
                # Process was already cleaned up or cancelled
                logger.info("Scan process was cancelled or already cleaned up")
                process_exited = not self._cancel_requested
                process_succeeded = process_exited and self._scan_completed

            async with self._state_lock:
                if not self._cancel_requested and process_exited:
                    if process and process.returncode != 0:
                        if not self.scan_error:
                            self.scan_error = f"Scan process exited with code {process.returncode}"
                            self.kng_instance.last_scan_error = self.scan_error
                        logger.error(f"Scan process failed with exit code: {process.returncode}")

        except Exception as e:
            async with self._state_lock:
                if not self._cancel_requested:
                    logger.error(f"Error reading scan output: {e}")
                    self.scan_error = str(e)
                    self.kng_instance.last_scan_error = str(e)

        finally:
            reload_succeeded = True
            # Keep the scanning guards active until the new on-disk state has
            # been loaded. Clearing them first allows a request to acquire a
            # read lock immediately before init(), recreating the deadlock.
            if process_exited:
                reload_succeeded = await self._reinitialize_kng_instance()

            async with self._state_lock:
                logger.info(
                    "Cleaning up scan state: is_scanning=False, "
                    "kng_instance.scanning=False (process_exited=%s, "
                    "process_succeeded=%s, reload_succeeded=%s)",
                    process_exited,
                    process_succeeded,
                    reload_succeeded,
                )
                self.scan_process = None
                self.scan_task = None
                self.is_scanning = False
                self.kng_instance.scanning = False
                self.kng_instance.last_scan_end_time = time.time()
                # Clear error on successful completion (process exited normally and no cancel requested)
                if (
                    process_succeeded
                    and reload_succeeded
                    and not self._cancel_requested
                ):
                    self.kng_instance.last_scan_error = None
                elif self._cancel_requested and reload_succeeded:
                    self.kng_instance.last_scan_error = None
                elif not reload_succeeded:
                    reload_error = (
                        "Scan data was persisted, but the server failed to "
                        "reload it; restart the server"
                    )
                    self.scan_error = reload_error
                    self.kng_instance.last_scan_error = reload_error
                self.kng_instance.scan_progress = self.scan_progress
                self.kng_instance.save_status()
                finished_session_id = self.session_id

            # Cleanup session from global sessions
            if finished_session_id:
                asyncio.create_task(self._cleanup_session(finished_session_id))

    async def cancel_scan(self):
        """Cancel the current scan by killing the process"""
        async with self._state_lock:
            if not self.is_scanning:
                # Sync kng_instance state if out of sync
                if self.kng_instance.scanning:
                    logger.info("State out of sync: is_scanning=False but kng_instance.scanning=True, fixing...")
                    self.kng_instance.scanning = False
                    self.kng_instance.last_scan_end_time = time.time()
                logger.info("No scan in progress")
                return False

            if self.scan_process is None or self.is_reloading:
                logger.info("Scan subprocess is starting or storage is reloading")
                return False

            self._cancel_requested = True
            process = self.scan_process
            task = self.scan_task

        def stop_process():
            if process.poll() is not None:
                return
            try:
                if sys.platform == "win32":
                    process.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            except ProcessLookupError:
                pass

        try:
            await asyncio.to_thread(stop_process)
        except (OSError, subprocess.TimeoutExpired):
            logger.exception("Could not stop scan subprocess %s", process.pid)
            return False
        if task is not None:
            await asyncio.shield(task)
        return True


def create_api(kng_instance: kng) -> FastAPI:
    # Clean up stale temp dirs from previous runs
    _cleanup_stale_completion_dirs()

    # Create scan process manager
    scan_manager = ScanProcessManager(kng_instance)
    # Sync saved status progress into scan_manager (so /status returns historical data)
    scan_manager.init_from_saved_status()

    # Store default configuration from startup (command line args and environment variables)
    default_config = None
    # Store per-parameter user configuration flags
    # Structure: {"llm": {"model": True, "api_key": False, "base_url": False}, ...}
    # True means user has configured this parameter, False means using default
    user_config_flags = None

    # Capture default configuration immediately (not in lifespan, because this API is mounted as a sub-app)
    llm_params = kng_instance._get_llm_model_params()
    vision_params = kng_instance._get_vision_model_params()
    embedding_params = kng_instance._get_embedding_params()
    default_config = {
        "llm": {
            "model": llm_params.get("model"),
            "base_url": llm_params.get("base_url"),
            "api_key": llm_params.get("api_key"),
            "max_tokens": llm_params.get("max_tokens"),
        },
        "vision": {
            "model": vision_params.get("model"),
            "base_url": vision_params.get("base_url"),
            "api_key": vision_params.get("api_key"),
            "max_tokens": vision_params.get("max_tokens"),
        },
        "embedding": {
            "model": embedding_params.get("model"),
            "base_url": embedding_params.get("base_url"),
            "api_key": embedding_params.get("api_key"),
            "max_token_size": embedding_params.get("max_token_size"),
        },
    }
    logger.info(f"Default configuration captured at API creation time")

    # Capture default scan configuration from kng_instance attributes at startup
    default_scan_config = {
        "enable_image": kng_instance.enable_image,
        "enable_table": kng_instance.enable_table,
        "enable_equation": kng_instance.enable_equation,
        "parser": kng_instance.parser,
        "mineru_api_url": kng_instance.mineru_api_url,
        "docling_api_url": kng_instance.docling_api_url,
        "skip_entity_extraction": False,
    }
    logger.info(f"Default scan configuration captured at API creation time")

    # Register default session_id for callback validation during lifespan
    # kng_instance and scan_manager are global singletons, no need to store them
    @asynccontextmanager
    async def lifespan(api: FastAPI) -> AsyncGenerator:
        # Startup
        async with _session_lock:
            _scan_sessions.add("default")
        await kng_instance.start_bot()
        yield
        # Shutdown (cleanup if needed)
        async with _session_lock:
            _scan_sessions.discard("default")

    api = FastAPI(lifespan=lifespan)

    auth_cookie_name = "kng_session"
    auth_cookie_secure = os.getenv("KNG_AUTH_COOKIE_SECURE", "false").lower() in {
        "1", "true", "yes", "on"
    }

    def _current_user(request: Request) -> dict:
        user = getattr(request.state, "user", None)
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required")
        return user

    def _record_user_activity(
        user: dict,
        action: str,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        content: Optional[dict] = None,
        deduplicate: bool = False,
        accumulate_counts: bool = False,
    ) -> None:
        """Best-effort activity logging must not break the user's main action."""
        try:
            get_auth_db().record_activity(
                user_id=user.get("id"),
                username=user.get("username"),
                action=action,
                target_type=target_type,
                target_id=target_id,
                content=content,
                deduplicate=deduplicate,
                accumulate_counts=accumulate_counts,
            )
        except Exception as exc:
            logger.error("Failed to record user activity %s: %s", action, exc)

    def _set_auth_cookie(response: JSONResponse, token: str) -> None:
        days = get_auth_db().session_days
        response.set_cookie(
            key=auth_cookie_name,
            value=token,
            max_age=days * 24 * 60 * 60,
            httponly=True,
            secure=auth_cookie_secure,
            samesite="lax",
            path="/",
        )

    def _admin_only_request(path: str, method: str) -> bool:
        def matches(prefix: str) -> bool:
            return path == prefix or path.startswith(prefix + "/")

        # These read APIs expose parsing configuration or raw text chunks,
        # which are only presented in the two administrator side panels.
        if any(
            matches(prefix)
            for prefix in (
                "/admin",
                "/documents",
                "/chunks",
                "/config/model",
                "/config/scan",
            )
        ):
            return True
        if path in {"/scan/start", "/scan/cancel"}:
            return True
        # All filesystem and knowledge-graph mutations are administrator-only.
        if method.upper() != "GET" and any(
            matches(prefix)
            for prefix in ("/files", "/entities", "/relations")
        ):
            return True
        return False

    def _knowledge_base_mutation(path: str, method: str) -> bool:
        """Identify writes that must not race with the scan subprocess."""
        if method.upper() == "GET":
            return False

        def matches(prefix: str) -> bool:
            return path == prefix or path.startswith(prefix + "/")

        return any(
            matches(prefix)
            for prefix in (
                "/documents",
                "/chunks",
                "/files",
                "/entities",
                "/relations",
            )
        )

    @api.middleware("http")
    async def authenticate_request(request: Request, call_next):
        path = request.url.path
        # This FastAPI application is mounted at /api by kng_server.py.
        # request.url.path includes that mount prefix while the routes below
        # are declared relative to the sub-application. Normalize it before
        # deciding whether an endpoint is public.
        root_path = request.scope.get("root_path", "")
        if root_path and path.startswith(root_path):
            path = path[len(root_path):] or "/"
        public = (
            path == "/"
            or path.startswith("/auth/")
            or path in {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
            or "/callback/" in path
        )
        if public:
            return await call_next(request)
        try:
            user = get_auth_db().user_for_session(
                request.cookies.get(auth_cookie_name)
            )
        except Exception as exc:
            logger.error(f"Authentication database unavailable: {exc}")
            return JSONResponse(
                {"detail": "Authentication service unavailable"}, status_code=503
            )
        if not user:
            return JSONResponse({"detail": "Authentication required"}, status_code=401)
        request.state.user = user
        if _admin_only_request(path, request.method) and user.get("role") != "admin":
            return JSONResponse(
                {"detail": "Administrator permission required"},
                status_code=403,
            )
        # Once reload owns the synchronous writer lock, a route that requests
        # a reader lock on the event-loop thread would deadlock the reload
        # coroutine. /status is deliberately lock-free; briefly reject other
        # work until the newly persisted storages are ready.
        storage_unavailable = scan_manager.is_reloading or scan_manager.embedded_vectors_suspended
        if storage_unavailable and path not in {"/status", "/scan/cancel"}:
            return JSONResponse(
                {"detail": "Knowledge base is temporarily unavailable during document scanning"},
                status_code=503,
            )
        if scan_manager.is_scanning and _knowledge_base_mutation(
            path, request.method
        ):
            return JSONResponse(
                {
                    "detail": (
                        "Knowledge base changes are disabled while document "
                        "scanning is in progress"
                    )
                },
                status_code=409,
            )
        return await call_next(request)

    @api.post("/auth/register")
    async def register_user(request: Request):
        data = await request.json()
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        display_name = str(data.get("display_name", "")).strip() or username
        invite_code = str(data.get("invite_code", ""))
        if not re.fullmatch(r"[\w.\-\u4e00-\u9fff]{3,64}", username):
            raise HTTPException(
                status_code=400,
                detail="用户名须为 3-64 个中文、字母、数字、点、横线或下划线",
            )
        if len(password) < 8 or len(password) > 128:
            raise HTTPException(status_code=400, detail="密码长度须为 8-128 位")
        if not display_name or len(display_name) > 100:
            raise HTTPException(status_code=400, detail="显示名称长度须为 1-100 位")
        try:
            db = get_auth_db()
            user = db.register_user(
                username, password, display_name, invite_code
            )
            token = db.create_session(user["id"])
        except RegistrationInviteError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            if "Duplicate entry" in str(exc):
                raise HTTPException(status_code=409, detail="用户名已存在")
            raise
        response = JSONResponse({"user": user}, status_code=201)
        _set_auth_cookie(response, token)
        _record_user_activity(user, "login", content={"source": "register"})
        return response

    @api.get("/auth/registration-status")
    async def registration_status():
        return JSONResponse(
            {"requires_invite": get_auth_db().registration_requires_invite()}
        )

    @api.post("/auth/login")
    async def login_user(request: Request):
        data = await request.json()
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        db = get_auth_db()
        user = db.authenticate(username, password)
        if not user:
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        token = db.create_session(user["id"])
        response = JSONResponse({"user": user})
        _set_auth_cookie(response, token)
        _record_user_activity(user, "login", content={"source": "password"})
        return response

    @api.post("/auth/reset-password")
    async def reset_password(request: Request):
        data = await request.json()
        username = str(data.get("username", "")).strip()
        reset_code = str(data.get("reset_code", "")).strip()
        new_password = str(data.get("new_password", ""))
        if not username or not reset_code:
            raise HTTPException(status_code=400, detail="请输入用户名和重置码")
        if len(new_password) < 8 or len(new_password) > 128:
            raise HTTPException(status_code=400, detail="新密码长度须为 8-128 位")
        try:
            user = get_auth_db().reset_password_with_code(
                username, reset_code, new_password
            )
        except PasswordResetError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        _record_user_activity(
            user,
            "password_reset",
            target_type="user",
            target_id=user["id"],
        )
        return JSONResponse({"message": "密码重置成功，请使用新密码登录"})

    @api.get("/auth/me")
    async def get_current_user(request: Request):
        token = request.cookies.get(auth_cookie_name)
        user = get_auth_db().user_for_session(token)
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required")
        return JSONResponse({"user": user})

    @api.post("/auth/logout")
    async def logout_user(request: Request):
        db = get_auth_db()
        token = request.cookies.get(auth_cookie_name)
        user = db.user_for_session(token)
        db.delete_session(token)
        if user:
            _record_user_activity(user, "logout")
        response = JSONResponse({"message": "Logged out"})
        response.delete_cookie(auth_cookie_name, path="/")
        return response

    @api.get("/admin/activity-logs")
    async def get_activity_logs(request: Request, limit: int = 50):
        _current_user(request)
        safe_limit = max(1, min(limit, 500))
        return JSONResponse(
            {"logs": get_auth_db().list_activity_logs(safe_limit)}
        )

    @api.get("/admin/users")
    async def list_users(request: Request):
        _current_user(request)
        return JSONResponse({"users": get_auth_db().list_users()})

    @api.post("/admin/users/{user_id}/password-reset-code")
    async def create_password_reset_code(user_id: str, request: Request):
        admin = _current_user(request)
        db = get_auth_db()
        target_user = db.get_user(user_id)
        if not target_user:
            raise HTTPException(status_code=404, detail="用户不存在")
        try:
            reset = db.create_password_reset_code(
                user_id=user_id,
                created_by=admin["id"],
                valid_minutes=30,
            )
        except PasswordResetError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        _record_user_activity(
            admin,
            "password_reset_code_created",
            target_type="user",
            target_id=user_id,
            content={"target_username": target_user["username"]},
        )
        return JSONResponse(
            {"reset": {**reset, "user": target_user}}, status_code=201
        )

    @api.get("/admin/registration-invite")
    async def get_registration_invite(request: Request):
        _current_user(request)
        invite = get_auth_db().get_active_registration_invite()
        return JSONResponse({"invite": invite})

    @api.post("/admin/registration-invite")
    async def create_registration_invite(request: Request):
        user = _current_user(request)
        invite = get_auth_db().create_registration_invite(
            user["id"], valid_hours=100
        )
        return JSONResponse({"invite": invite}, status_code=201)

    @api.delete("/admin/registration-invite")
    async def revoke_registration_invite(request: Request):
        _current_user(request)
        get_auth_db().revoke_registration_invite()
        return JSONResponse({"message": "邀请码已停用"})

    @api.patch("/auth/settings")
    async def update_user_settings(request: Request):
        user = get_auth_db().user_for_session(
            request.cookies.get(auth_cookie_name)
        )
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required")
        data = await request.json()
        display_name = data.get("display_name")
        if display_name is not None:
            display_name = str(display_name).strip()
            if not display_name or len(display_name) > 100:
                raise HTTPException(status_code=400, detail="显示名称长度须为 1-100 位")
        show_others = data.get("show_other_annotations")
        if show_others is not None and not isinstance(show_others, bool):
            raise HTTPException(
                status_code=400, detail="show_other_annotations must be boolean"
            )
        preferences = {}
        enum_preferences = {
            "default_preview_layout": {"vertical", "horizontal"},
            "interface_density": {"comfortable", "compact"},
            "default_response_type": {
                "Multiple Paragraphs",
                "Single Paragraph",
                "Bullet Points",
            },
        }
        for key, allowed in enum_preferences.items():
            if key in data:
                value = data[key]
                if value not in allowed:
                    raise HTTPException(
                        status_code=400, detail=f"Invalid value for {key}"
                    )
                preferences[key] = value
        if "default_top_k" in data:
            top_k = data["default_top_k"]
            if (
                isinstance(top_k, bool)
                or not isinstance(top_k, int)
                or not 1 <= top_k <= 100
            ):
                raise HTTPException(
                    status_code=400, detail="default_top_k must be between 1 and 100"
                )
            preferences["default_top_k"] = top_k
        updated = get_auth_db().update_user(
            user["id"],
            display_name=display_name,
            show_other_annotations=show_others,
            preferences=preferences,
        )
        return JSONResponse({"user": updated})

    @api.post("/auth/password")
    async def change_user_password(request: Request):
        user = get_auth_db().user_for_session(
            request.cookies.get(auth_cookie_name)
        )
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required")
        data = await request.json()
        current_password = str(data.get("current_password", ""))
        new_password = str(data.get("new_password", ""))
        if len(new_password) < 8 or len(new_password) > 128:
            raise HTTPException(status_code=400, detail="新密码长度须为 8-128 位")
        if current_password == new_password:
            raise HTTPException(status_code=400, detail="新密码不能与当前密码相同")
        if not get_auth_db().change_password(
            user["id"], current_password, new_password
        ):
            raise HTTPException(status_code=400, detail="当前密码不正确")
        return JSONResponse({"message": "Password changed"})


    def format_datetime(dt: Any) -> Optional[str]:
        """Format datetime to ISO format string with timezone information

        Args:
            dt: Datetime object, string, or None

        Returns:
            ISO format string with timezone information, or None if input is None
        """
        if dt is None:
            return None
        if isinstance(dt, str):
            return dt

        # Check if datetime object has timezone information
        if isinstance(dt, datetime):
            # If datetime object has no timezone info (naive datetime), add UTC timezone
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

        # Return ISO format string with timezone information
        return dt.isoformat()


    @api.route("/")
    async def hello_world(request: Request):
        return JSONResponse({"message": "Hello, World!"})


    @api.route("/status")
    async def status(request: Request):
        # Do not acquire kng_instance.rwlocker here. During post-scan reload
        # the reload coroutine owns its writer lock; the former synchronous
        # getter blocked the event loop and prevented both reload and Ctrl+C.
        scanning = bool(scan_manager.is_scanning or kng_instance.scanning)
        last_scan_start_time = kng_instance.last_scan_start_time
        last_scan_end_time = kng_instance.last_scan_end_time
        last_scan_error = kng_instance.last_scan_error
        
        # Get progress from ScanProcessManager (independent progress tracking for external scan process)
        async with scan_manager._progress_lock:
            progress = scan_manager.scan_progress

        # Helper function to serialize FileProgress to dict
        def serialize_file_progress(fp: FileProgress) -> dict:
            return {
                "stage": fp.stage,
                "progress": fp.progress,
                "parsing_current": fp.parsing_current,
                "parsing_total": fp.parsing_total,
                "parsing_stage": fp.parsing_stage,
                "parsing_stage_progress": fp.parsing_stage_progress,
                "parsing_progress": fp.parsing_progress,
                "parsing_cumulative_progress": fp.parsing_cumulative_progress,
                "parsing_stages_history": fp.parsing_stages_history,
                "multimodal_total": fp.multimodal_total,
                "multimodal_completed": fp.multimodal_completed,
                "multimodal_progress": fp.multimodal_progress,
                "text_insert_total": fp.text_insert_total,
                "text_insert_processed": fp.text_insert_processed,
                "text_insert_progress": fp.text_insert_progress,
                "ee_total": fp.ee_total,
                "ee_processed": fp.ee_processed,
                "ee_started_chunks": fp.ee_started_chunks,
                "ee_progress": fp.ee_progress,
                "em_total": fp.em_total,
                "em_processed": fp.em_processed,
                "em_progress": fp.em_progress,
                "em_phase1_total": fp.em_phase1_total,
                "em_phase1_processed": fp.em_phase1_processed,
                "em_phase1_started": fp.em_phase1_started,
                "em_phase1_progress": fp.em_phase1_progress,
                "em_phase2_total": fp.em_phase2_total,
                "em_phase2_processed": fp.em_phase2_processed,
                "em_phase2_started": fp.em_phase2_started,
                "em_phase2_progress": fp.em_phase2_progress,
                "em_phase3_total": fp.em_phase3_total,
                "em_phase3_processed": fp.em_phase3_processed,
                "em_phase3_progress": fp.em_phase3_progress,
                "rm_total": fp.rm_total,
                "rm_processed": fp.rm_processed,
                "rm_progress": fp.rm_progress,
                "mm_ee_total": fp.mm_ee_total,
                "mm_ee_processed": fp.mm_ee_processed,
                "mm_ee_started_chunks": fp.mm_ee_started_chunks,
                "mm_ee_progress": fp.mm_ee_progress,
                "mm_em_total": fp.mm_em_total,
                "mm_em_processed": fp.mm_em_processed,
                "mm_em_progress": fp.mm_em_progress,
                "mm_em_phase1_total": fp.mm_em_phase1_total,
                "mm_em_phase1_processed": fp.mm_em_phase1_processed,
                "mm_em_phase1_started": fp.mm_em_phase1_started,
                "mm_em_phase1_progress": fp.mm_em_phase1_progress,
                "mm_em_phase2_total": fp.mm_em_phase2_total,
                "mm_em_phase2_processed": fp.mm_em_phase2_processed,
                "mm_em_phase2_started": fp.mm_em_phase2_started,
                "mm_em_phase2_progress": fp.mm_em_phase2_progress,
                "mm_em_phase3_total": fp.mm_em_phase3_total,
                "mm_em_phase3_processed": fp.mm_em_phase3_processed,
                "mm_em_phase3_progress": fp.mm_em_phase3_progress,
                "mm_rm_total": fp.mm_rm_total,
                "mm_rm_processed": fp.mm_rm_processed,
                "mm_rm_progress": fp.mm_rm_progress,
                "llm_calls_started": fp.llm_calls_started,
                "llm_calls_completed": fp.llm_calls_completed,
                "embed_calls_started": fp.embed_calls_started,
                "embed_calls_completed": fp.embed_calls_completed,
                "in_multimodal_extract": fp.in_multimodal_extract,
                "error": fp.error,
            }

        # Build scan_config from kng_instance._last_scan_config
        scan_config = None
        if kng_instance._last_scan_config:
            scan_config = {
                "enable_image": kng_instance._last_scan_config.get("enable_image", True),
                "enable_table": kng_instance._last_scan_config.get("enable_table", True),
                "enable_equation": kng_instance._last_scan_config.get("enable_equation", True),
                "parser": kng_instance._last_scan_config.get("parser"),
                "mineru_api_url": kng_instance._last_scan_config.get("mineru_api_url"),
                "docling_api_url": kng_instance._last_scan_config.get("docling_api_url"),
                "skip_entity_extraction": kng_instance._last_scan_config.get("skip_entity_extraction", False),
            }

        return JSONResponse({
            "scanning": scanning,
            "last_scan_start_time": int(last_scan_start_time),
            "last_scan_end_time": int(last_scan_end_time),
            "scan_error": last_scan_error,
            "uptime_seconds": int(time.time() - app_start_time),
            "scan_config": scan_config,
            "progress": {
                # Overall scan progress
                "total_files": progress.total_files,
                "processed_files": progress.processed_files,
                "failed_files": progress.failed_files,
                "current_file": progress.current_file,
                "overall_progress": progress.overall_progress,
                # Current file stage
                "current_file_stage": progress.current_file_stage,
                "current_file_stage_progress": progress.current_file_stage_progress,
                "all_files": progress.all_files,
                # Per-file progress map - serialize FileProgress objects to dicts
                "file_progress": {
                    path: serialize_file_progress(fp)
                    for path, fp in progress.file_progress.items()
                },
            },
        })


    @api.route("/scan/start", methods=["POST"])
    async def scan(request: Request):
        import datetime
        logger.info(f"=== SCAN REQUEST RECEIVED at {datetime.datetime.now().isoformat()} ===")
        logger.info(f"Current scanning status: {kng_instance.scanning}")
        try:
            data = await request.json() if request.headers.get("Content-Type") == "application/json" else {}
            is_force = data.get("is_force", False)
            enable_image = data.get("enable_image", True)
            enable_table = data.get("enable_table", True)
            enable_equation = data.get("enable_equation", True)
            parser = data.get("parser", None)
            skip_entity_extraction = data.get("skip_entity_extraction", False)
            mineru_api_url = data.get("mineru_api_url", None)
            docling_api_url = data.get("docling_api_url", None)
            logger.info(f"Scan request data: is_force={is_force}, skip_entity_extraction={skip_entity_extraction}, enable_image={enable_image}, enable_table={enable_table}, enable_equation={enable_equation}, parser={parser}, mineru_api_url={mineru_api_url}, docling_api_url={docling_api_url}")

            internal_callback_base_url = _get_internal_callback_base_url()
            callback_url = (
                f"{internal_callback_base_url}/api/scan/progress/callback"
            )

            logger.info(f"Using callback URL: {callback_url}")

            await scan_manager.start_scan(is_force=is_force, callback_url=callback_url, skip_entity_extraction=skip_entity_extraction, enable_image=enable_image, enable_table=enable_table, enable_equation=enable_equation, parser=parser, mineru_api_url=mineru_api_url, docling_api_url=docling_api_url)

            # Log any scan errors but don't fail the request
            if scan_manager.scan_error:
                logger.warning(f"Scan completed with errors: {scan_manager.scan_error}")

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error during scan: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=str(e))

        return JSONResponse({"message": "Scan completed successfully"}, status_code=200)

    @api.route("/scan/cancel", methods=["POST"])
    async def cancel_scan_endpoint(request: Request):
        """Cancel the current scan"""
        try:
            success = await scan_manager.cancel_scan()
            if success:
                return JSONResponse({"message": "Scan cancelled successfully"}, status_code=200)
            else:
                # Return 200 even if no scan in progress - this is not an error
                return JSONResponse({"message": "No scan in progress"}, status_code=200)
        except Exception as e:
            logger.error(f"Error cancelling scan: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=str(e))

    @api.post("/scan/progress/callback/{session_id}")
    async def scan_progress_callback(session_id: str, request: Request):
        """
        Callback endpoint for scan process to report progress.
        Called by kng_scan.py during scanning.

        Expected data format from kng_scan.py (complete ScanProgress copy):
        {
            "type": "progress",
            "data": {
                "total_files": int,
                "processed_files": int,
                "failed_files": int,
                "current_file": str,
                "current_file_stage": str,
                "current_file_stage_progress": float,
                "parsing_current": int,
                "parsing_total": int,
                "parsing_stage": str,
                "parsing_stage_progress": float,
                "parsing_progress": float,
                "parsing_cumulative_progress": float,
                "parsing_stages_history": list,
                "multimodal_completed": int,
                "multimodal_total": int,
                "multimodal_progress": float,
                "text_insert_total": int,
                "text_insert_processed": int,
                "text_insert_progress": float,
                "overall_progress": float,
                "file_progress": dict,
                "ee_total": int,
                "ee_processed": int,
                "ee_progress": float,
                "em_total": int,
                "em_processed": int,
                "em_progress": float,
                "em_phase1_total": int,
                "em_phase1_processed": int,
                "em_phase1_progress": float,
                "em_phase2_total": int,
                "em_phase2_processed": int,
                "em_phase2_progress": float,
                "em_phase3_total": int,
                "em_phase3_processed": int,
                "em_phase3_progress": float,
                "rm_total": int,
                "rm_processed": int,
                "rm_progress": float
            }
        }
        """
        try:
            data = await request.json()
            logger.info(f"Callback received from session {session_id}: {data.get('type', 'unknown')}")
            callback_type = data.get("type", "progress")
            progress_data = data.get("data", {})

            # Validate session_id - kng_instance and scan_manager are global singletons
            async with _session_lock:
                if session_id not in _scan_sessions:
                    logger.warning(f"Unknown session_id: {session_id}, ignoring callback")
                    return JSONResponse({"status": "error", "message": "Unknown session_id"})

            # Update progress based on callback type
            if callback_type == "progress":
                # Ignore progress updates after scan completion to prevent overwriting 100%
                if scan_manager._scan_completed:
                    logger.debug("Ignoring progress update after scan completion")
                    return JSONResponse({"status": "ok"})

                # Update ScanProcessManager's independent progress tracking
                async with scan_manager._progress_lock:
                    progress = scan_manager.scan_progress

                    # Update all fields from progress_data (kng_scan.py sends complete ScanProgress copy)
                    # Basic progress
                    progress.total_files = progress_data.get("total_files", progress.total_files)
                    progress.processed_files = progress_data.get("processed_files", progress.processed_files)
                    progress.failed_files = progress_data.get("failed_files", progress.failed_files)
                    progress.current_file = progress_data.get("current_file", progress.current_file)

                    # Stage information
                    progress.current_file_stage = progress_data.get("current_file_stage", progress.current_file_stage)
                    progress.current_file_stage_progress = progress_data.get("current_file_stage_progress", progress.current_file_stage_progress)

                    # Overall progress
                    progress.overall_progress = progress_data.get("overall_progress", progress.overall_progress)

                    # File progress - convert dicts to FileProgress objects
                    file_progress_data = progress_data.get("file_progress", {})
                    if file_progress_data:
                        for file_path, fp_dict in file_progress_data.items():
                            if isinstance(fp_dict, dict):
                                fp = FileProgress()
                                fp.stage = fp_dict.get("stage", "")
                                fp.progress = fp_dict.get("progress", 0)
                                fp.parsing_current = fp_dict.get("parsing_current", 0)
                                fp.parsing_total = fp_dict.get("parsing_total", 0)
                                fp.parsing_stage = fp_dict.get("parsing_stage", "")
                                fp.parsing_stage_progress = fp_dict.get("parsing_stage_progress", 0)
                                fp.parsing_progress = fp_dict.get("parsing_progress", 0)
                                fp.parsing_cumulative_progress = fp_dict.get("parsing_cumulative_progress", 0)
                                fp.parsing_stages_history = fp_dict.get("parsing_stages_history", [])
                                fp.multimodal_total = fp_dict.get("multimodal_total", 0)
                                fp.multimodal_completed = fp_dict.get("multimodal_completed", 0)
                                fp.multimodal_progress = fp_dict.get("multimodal_progress", 0)
                                fp.text_insert_total = fp_dict.get("text_insert_total", 0)
                                fp.text_insert_processed = fp_dict.get("text_insert_processed", 0)
                                fp.text_insert_progress = fp_dict.get("text_insert_progress", 0)
                                fp.ee_total = fp_dict.get("ee_total", 0)
                                fp.ee_processed = fp_dict.get("ee_processed", 0)
                                fp.ee_started_chunks = fp_dict.get("ee_started_chunks", 0)
                                fp.ee_progress = fp_dict.get("ee_progress", 0)
                                fp.em_total = fp_dict.get("em_total", 0)
                                fp.em_processed = fp_dict.get("em_processed", 0)
                                fp.em_progress = fp_dict.get("em_progress", 0)
                                fp.em_phase1_total = fp_dict.get("em_phase1_total", 0)
                                fp.em_phase1_processed = fp_dict.get("em_phase1_processed", 0)
                                fp.em_phase1_started = fp_dict.get("em_phase1_started", 0)
                                fp.em_phase1_progress = fp_dict.get("em_phase1_progress", 0)
                                fp.em_phase2_total = fp_dict.get("em_phase2_total", 0)
                                fp.em_phase2_processed = fp_dict.get("em_phase2_processed", 0)
                                fp.em_phase2_started = fp_dict.get("em_phase2_started", 0)
                                fp.em_phase2_progress = fp_dict.get("em_phase2_progress", 0)
                                fp.em_phase3_total = fp_dict.get("em_phase3_total", 0)
                                fp.em_phase3_processed = fp_dict.get("em_phase3_processed", 0)
                                fp.em_phase3_progress = fp_dict.get("em_phase3_progress", 0)
                                fp.rm_total = fp_dict.get("rm_total", 0)
                                fp.rm_processed = fp_dict.get("rm_processed", 0)
                                fp.rm_progress = fp_dict.get("rm_progress", 0)
                                fp.mm_ee_total = fp_dict.get("mm_ee_total", 0)
                                fp.mm_ee_processed = fp_dict.get("mm_ee_processed", 0)
                                fp.mm_ee_started_chunks = fp_dict.get("mm_ee_started_chunks", 0)
                                fp.mm_ee_progress = fp_dict.get("mm_ee_progress", 0)
                                fp.mm_em_total = fp_dict.get("mm_em_total", 0)
                                fp.mm_em_processed = fp_dict.get("mm_em_processed", 0)
                                fp.mm_em_progress = fp_dict.get("mm_em_progress", 0)
                                fp.mm_em_phase1_total = fp_dict.get("mm_em_phase1_total", 0)
                                fp.mm_em_phase1_processed = fp_dict.get("mm_em_phase1_processed", 0)
                                fp.mm_em_phase1_started = fp_dict.get("mm_em_phase1_started", 0)
                                fp.mm_em_phase1_progress = fp_dict.get("mm_em_phase1_progress", 0)
                                fp.mm_em_phase2_total = fp_dict.get("mm_em_phase2_total", 0)
                                fp.mm_em_phase2_processed = fp_dict.get("mm_em_phase2_processed", 0)
                                fp.mm_em_phase2_started = fp_dict.get("mm_em_phase2_started", 0)
                                fp.mm_em_phase2_progress = fp_dict.get("mm_em_phase2_progress", 0)
                                fp.mm_em_phase3_total = fp_dict.get("mm_em_phase3_total", 0)
                                fp.mm_em_phase3_processed = fp_dict.get("mm_em_phase3_processed", 0)
                                fp.mm_em_phase3_progress = fp_dict.get("mm_em_phase3_progress", 0)
                                fp.mm_rm_total = fp_dict.get("mm_rm_total", 0)
                                fp.mm_rm_processed = fp_dict.get("mm_rm_processed", 0)
                                fp.mm_rm_progress = fp_dict.get("mm_rm_progress", 0)
                                fp.llm_calls_started = fp_dict.get("llm_calls_started", 0)
                                fp.llm_calls_completed = fp_dict.get("llm_calls_completed", 0)
                                fp.embed_calls_started = fp_dict.get("embed_calls_started", 0)
                                fp.embed_calls_completed = fp_dict.get("embed_calls_completed", 0)
                                fp.in_multimodal_extract = fp_dict.get("in_multimodal_extract", False)
                                fp.error = fp_dict.get("error", None)
                                progress.file_progress[file_path] = fp
                            else:
                                # Already a FileProgress object
                                progress.file_progress[file_path] = fp_dict

                    logger.debug(f"Scan progress: {progress.processed_files}/{progress.total_files} ({progress.overall_progress:.1f}%), stage={progress.current_file_stage}")

            elif callback_type == "complete":
                logger.info(f"Scan completed: {progress_data}")

                # Mark scan as completed to prevent subsequent progress callbacks from overwriting 100%
                scan_manager._scan_completed = True

                # Update final progress from progress_data before marking as complete
                async with scan_manager._progress_lock:
                    progress = scan_manager.scan_progress
                    # Update all fields from progress_data (final progress)
                    progress.total_files = progress_data.get("total_files", progress.total_files)
                    progress.processed_files = progress_data.get("processed_files", progress.processed_files)
                    progress.failed_files = progress_data.get("failed_files", progress.failed_files)
                    progress.current_file = progress_data.get("current_file", progress.current_file)
                    progress.current_file_stage = "completed"
                    progress.current_file_stage_progress = 100.0
                    progress.overall_progress = 100.0

                    # Save file_progress from complete callback
                    # This contains all completed files from kng_scan.py accumulator
                    file_progress_data = progress_data.get("file_progress", {})
                    if file_progress_data:
                        for file_path, fp_dict in file_progress_data.items():
                            if isinstance(fp_dict, dict):
                                fp = FileProgress()
                                fp.stage = fp_dict.get("stage", "")
                                fp.progress = fp_dict.get("progress", 0)
                                fp.parsing_current = fp_dict.get("parsing_current", 0)
                                fp.parsing_total = fp_dict.get("parsing_total", 0)
                                fp.parsing_stage = fp_dict.get("parsing_stage", "")
                                fp.parsing_stage_progress = fp_dict.get("parsing_stage_progress", 0)
                                fp.parsing_progress = fp_dict.get("parsing_progress", 0)
                                fp.parsing_cumulative_progress = fp_dict.get("parsing_cumulative_progress", 0)
                                fp.parsing_stages_history = fp_dict.get("parsing_stages_history", [])
                                fp.multimodal_total = fp_dict.get("multimodal_total", 0)
                                fp.multimodal_completed = fp_dict.get("multimodal_completed", 0)
                                fp.multimodal_progress = fp_dict.get("multimodal_progress", 0)
                                fp.text_insert_total = fp_dict.get("text_insert_total", 0)
                                fp.text_insert_processed = fp_dict.get("text_insert_processed", 0)
                                fp.text_insert_progress = fp_dict.get("text_insert_progress", 0)
                                fp.ee_total = fp_dict.get("ee_total", 0)
                                fp.ee_processed = fp_dict.get("ee_processed", 0)
                                fp.ee_started_chunks = fp_dict.get("ee_started_chunks", 0)
                                fp.ee_progress = fp_dict.get("ee_progress", 0)
                                fp.em_total = fp_dict.get("em_total", 0)
                                fp.em_processed = fp_dict.get("em_processed", 0)
                                fp.em_progress = fp_dict.get("em_progress", 0)
                                fp.em_phase1_total = fp_dict.get("em_phase1_total", 0)
                                fp.em_phase1_processed = fp_dict.get("em_phase1_processed", 0)
                                fp.em_phase1_started = fp_dict.get("em_phase1_started", 0)
                                fp.em_phase1_progress = fp_dict.get("em_phase1_progress", 0)
                                fp.em_phase2_total = fp_dict.get("em_phase2_total", 0)
                                fp.em_phase2_processed = fp_dict.get("em_phase2_processed", 0)
                                fp.em_phase2_started = fp_dict.get("em_phase2_started", 0)
                                fp.em_phase2_progress = fp_dict.get("em_phase2_progress", 0)
                                fp.em_phase3_total = fp_dict.get("em_phase3_total", 0)
                                fp.em_phase3_processed = fp_dict.get("em_phase3_processed", 0)
                                fp.em_phase3_progress = fp_dict.get("em_phase3_progress", 0)
                                fp.rm_total = fp_dict.get("rm_total", 0)
                                fp.rm_processed = fp_dict.get("rm_processed", 0)
                                fp.rm_progress = fp_dict.get("rm_progress", 0)
                                fp.mm_ee_total = fp_dict.get("mm_ee_total", 0)
                                fp.mm_ee_processed = fp_dict.get("mm_ee_processed", 0)
                                fp.mm_ee_started_chunks = fp_dict.get("mm_ee_started_chunks", 0)
                                fp.mm_ee_progress = fp_dict.get("mm_ee_progress", 0)
                                fp.mm_em_total = fp_dict.get("mm_em_total", 0)
                                fp.mm_em_processed = fp_dict.get("mm_em_processed", 0)
                                fp.mm_em_progress = fp_dict.get("mm_em_progress", 0)
                                fp.mm_em_phase1_total = fp_dict.get("mm_em_phase1_total", 0)
                                fp.mm_em_phase1_processed = fp_dict.get("mm_em_phase1_processed", 0)
                                fp.mm_em_phase1_started = fp_dict.get("mm_em_phase1_started", 0)
                                fp.mm_em_phase1_progress = fp_dict.get("mm_em_phase1_progress", 0)
                                fp.mm_em_phase2_total = fp_dict.get("mm_em_phase2_total", 0)
                                fp.mm_em_phase2_processed = fp_dict.get("mm_em_phase2_processed", 0)
                                fp.mm_em_phase2_started = fp_dict.get("mm_em_phase2_started", 0)
                                fp.mm_em_phase2_progress = fp_dict.get("mm_em_phase2_progress", 0)
                                fp.mm_em_phase3_total = fp_dict.get("mm_em_phase3_total", 0)
                                fp.mm_em_phase3_processed = fp_dict.get("mm_em_phase3_processed", 0)
                                fp.mm_em_phase3_progress = fp_dict.get("mm_em_phase3_progress", 0)
                                fp.mm_rm_total = fp_dict.get("mm_rm_total", 0)
                                fp.mm_rm_processed = fp_dict.get("mm_rm_processed", 0)
                                fp.mm_rm_progress = fp_dict.get("mm_rm_progress", 0)
                                fp.llm_calls_started = fp_dict.get("llm_calls_started", 0)
                                fp.llm_calls_completed = fp_dict.get("llm_calls_completed", 0)
                                fp.embed_calls_started = fp_dict.get("embed_calls_started", 0)
                                fp.embed_calls_completed = fp_dict.get("embed_calls_completed", 0)
                                fp.in_multimodal_extract = fp_dict.get("in_multimodal_extract", False)
                                fp.error = fp_dict.get("error", None)
                                progress.file_progress[file_path] = fp
                            else:
                                progress.file_progress[file_path] = fp_dict

                logger.info(f"Final progress updated: {progress.processed_files}/{progress.total_files}, overall={progress.overall_progress:.1f}%")

                await scan_manager._on_scan_complete(progress_data)

            elif callback_type == "error":
                error_msg = progress_data.get("message", "Unknown error")
                error_type = progress_data.get("type", "unknown")
                logger.error(f"Scan error ({error_type}): {error_msg}")
                await scan_manager._on_scan_error(progress_data)

            return JSONResponse({"status": "ok"}, status_code=200)

        except Exception as e:
            logger.error(f"Error in scan progress callback: {e}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=str(e))

    @api.get(
        "/files/list/{file_path:path}",
    )
    async def get_files(file_path: str = "/"):
        """
        List files in a directory.
        This endpoint lists files in the specified directory.
        Args:
            request (Request): The request body containing directory path.
        Returns:
            List of files in the specified directory.
        Raises:
            HTTPException: If an error occurs while listing files (500) or service is initializing (503).
        """
        try:
            files = await kng_instance.list_files(
                file_path=file_path,
            )
            return {
                "files": files,
            }
        except HTTPException:
            raise
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Error listing files: {error_msg}")
            logger.error(traceback.format_exc())
            # Return 503 Service Unavailable if initialization is not complete
            if "not initialized" in error_msg.lower():
                raise HTTPException(
                    status_code=503,
                    detail="Service is still initializing. Please wait and try again."
                )
            raise HTTPException(status_code=500, detail=error_msg)
    
    def _get_docx_preview_cache_path(source_path: Path) -> tuple[Path, str]:
        """Convert a legacy .doc file to a cached .docx preview with LibreOffice."""
        source_stat = source_path.stat()
        source_key = str(source_path.resolve())
        cache_key = hashlib.sha256(source_key.encode("utf-8")).hexdigest()
        cache_dir = (Path(kng_instance.data_dir) / "office_preview_cache" / cache_key).resolve()
        output_path = cache_dir / "preview.docx"
        metadata_path = cache_dir / "source.json"
        source_metadata = {
            "path": source_key,
            "size": source_stat.st_size,
            "mtime_ns": source_stat.st_mtime_ns,
        }

        if output_path.is_file() and metadata_path.is_file():
            try:
                if json.loads(metadata_path.read_text(encoding="utf-8")) == source_metadata:
                    return output_path, cache_key
            except (OSError, json.JSONDecodeError):
                pass

        executable_candidates = [
            shutil.which("soffice"),
            shutil.which("soffice.com"),
            shutil.which("libreoffice"),
            r"C:\\Program Files\\LibreOffice\\program\\soffice.com",
            r"C:\\Program Files (x86)\\LibreOffice\\program\\soffice.com",
        ]
        executable = next((candidate for candidate in executable_candidates if candidate and Path(candidate).is_file()), None)
        if not executable:
            raise RuntimeError("未检测到 LibreOffice，无法将 .doc 转换为 .docx 预览。")

        cache_dir.mkdir(parents=True, exist_ok=True)
        # LibreOffice keeps the source filename for the converted output.  Using
        # a short system-temp working directory avoids Windows MAX_PATH failures
        # for the deeply nested, Chinese-named input files.
        work_dir = Path(tempfile.mkdtemp(prefix="kng_doc_preview_"))
        profile_dir = work_dir / "profile"
        try:
            result = subprocess.run(
                [
                    str(executable),
                    "--headless",
                    f"-env:UserInstallation={profile_dir.as_uri()}",
                    "--convert-to", "docx",
                    "--outdir", str(work_dir),
                    str(source_path),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            converted_files = list(work_dir.glob("*.docx"))
            if result.returncode != 0 or not converted_files:
                detail = (result.stderr or result.stdout or "LibreOffice 未生成 DOCX 文件").strip()
                raise RuntimeError(f"DOC 转换失败：{detail[:500]}")

            temporary_output_path = output_path.with_name(
                f"{output_path.name}.{uuid.uuid4().hex}.tmp"
            )
            shutil.copy2(converted_files[0], temporary_output_path)
            os.replace(temporary_output_path, output_path)
            temp_metadata_path = metadata_path.with_name(
                f"{metadata_path.name}.{uuid.uuid4().hex}.tmp"
            )
            temp_metadata_path.write_text(json.dumps(source_metadata, ensure_ascii=False), encoding="utf-8")
            os.replace(temp_metadata_path, metadata_path)
            return output_path, cache_key
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("DOC 转换超时，请稍后重试。") from exc
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    @api.get("/files/converted/{cache_key}")
    async def get_converted_file(cache_key: str):
        """Serve only DOCX preview files generated in the private conversion cache."""
        if not re.fullmatch(r"[0-9a-f]{64}", cache_key):
            raise HTTPException(status_code=400, detail="Invalid converted file key")
        converted_file = (Path(kng_instance.data_dir) / "office_preview_cache" / cache_key / "preview.docx").resolve()
        if not converted_file.is_file():
            raise HTTPException(status_code=404, detail="Converted preview not found")
        from fastapi.responses import FileResponse
        return FileResponse(
            path=str(converted_file),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename="preview.docx",
        )

    @api.get("/files/preview/{file_path:path}")
    async def get_preview(file_path: str = "/"):
        """
        Preview a file's content.
        This endpoint returns the content of a file for preview purposes.
        Args:
            file_path (str): The path to the file to preview
        Returns:
            File content based on its type (text, html, pdf, image, etc.)
        Raises:
            HTTPException: If an error occurs while reading the file (500) or file not found (404)
        """
        try:
            import os
            from pathlib import Path

            # Check if the path refers to a single file
            path_obj = Path(kng_instance.input_dir) / file_path.lstrip('/')

            if not path_obj.exists():
                raise HTTPException(status_code=404, detail=f"File not found: {path_obj}")

            if path_obj.is_dir():
                raise HTTPException(status_code=400, detail="Cannot preview directory")

            # Determine file type based on extension
            file_extension = path_obj.suffix.lower()

            # Define supported text file extensions
            text_extensions = {'.txt', '.md', '.py', '.js', '.ts', '.jsx', '.tsx', '.html', '.htm',
                               '.css', '.json', '.xml', '.yaml', '.yml', '.csv', '.log', '.sql',
                               '.sh', '.c', '.cpp', '.java', '.rb', '.php', '.go', '.rs', '.toml'}

            # Define supported image extensions
            image_extensions = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.svg', '.webp'}

            if file_extension in text_extensions:
                # Read text-based files
                try:
                    with open(path_obj, 'r', encoding='utf-8') as f:
                        content = f.read()

                    return {
                        "type": "text",
                        "content": content
                    }
                except UnicodeDecodeError:
                    # If UTF-8 fails, try other encodings or return as binary
                    try:
                        with open(path_obj, 'r', encoding='latin-1') as f:
                            content = f.read()

                        return {
                            "type": "text",
                            "content": content
                        }
                    except Exception as decode_error:
                        # If all encodings fail, return an error
                        logger.error(f"Error decoding file {file_path}: {str(decode_error)}")
                        raise HTTPException(status_code=500, detail="Could not decode file content")

            elif file_extension in image_extensions:
                # For images, return a URL that serves the image through the API
                # Ensure proper URL formatting with path separator
                api_url = f"/api/files/content/{file_path.lstrip('/')}" if file_path.startswith('/') else f"/api/files/content/{file_path}"

                return {
                    "type": "image",
                    "url": api_url
                }

            elif file_extension == '.pdf':
                # For PDFs, return a URL that serves the PDF through the API
                # Ensure proper URL formatting with path separator
                api_url = f"/api/files/content/{file_path.lstrip('/')}" if file_path.startswith('/') else f"/api/files/content/{file_path}"

                return {
                    "type": "pdf",
                    "url": api_url
                }

            elif file_extension == '.doc':
                # Browsers cannot reliably decode the binary .doc format. Convert it on
                # demand and let the existing DOCX renderer display the cached result.
                try:
                    _, cache_key = _get_docx_preview_cache_path(path_obj)
                    return {
                        "type": "office",
                        "office_kind": "docx",
                        "url": f"/api/files/converted/{cache_key}",
                    }
                except RuntimeError as conversion_error:
                    logger.warning("Unable to convert legacy DOC preview %s: %s", file_path, conversion_error)
                    return {
                        "type": "unknown",
                        "message": str(conversion_error),
                    }

                # For legacy .doc files, extract text using olefile
                try:
                    import olefile
                    ole = olefile.OleFileIO(str(path_obj))

                    text_parts = []

                    # Try to extract text from WordDocument stream
                    if ole.exists('WordDocument'):
                        try:
                            doc_data = ole.openstream('WordDocument').read()

                            # Try different encodings commonly used in .doc files
                            for encoding in ['utf-16-le', 'utf-16-be', 'gbk', 'gb2312', 'windows-1252']:
                                try:
                                    text = doc_data.decode(encoding, errors='ignore')
                                    # Clean up control characters but keep newlines and tabs
                                    text = ''.join(c if c.isprintable() or c in '\n\r\t' else ' ' for c in text)
                                    # Normalize whitespace
                                    text = ' '.join(text.split())
                                    # Filter out very short or mostly garbage text
                                    if len(text) > 50 and sum(1 for c in text if c.isalpha() or c.isdigit() or c in ' \n') / len(text) > 0.5:
                                        text_parts.append(text)
                                        break
                                except:
                                    continue
                        except Exception as e:
                            logger.debug(f"Failed to extract from WordDocument stream: {e}")

                    # Try 1Table or 0Table streams as fallback
                    if not text_parts:
                        for table_name in ['1Table', '0Table']:
                            if ole.exists(table_name):
                                try:
                                    table_data = ole.openstream(table_name).read()
                                    for encoding in ['utf-16-le', 'utf-16-be', 'gbk', 'gb2312', 'windows-1252']:
                                        try:
                                            text = table_data.decode(encoding, errors='ignore')
                                            text = ''.join(c if c.isprintable() or c in '\n\r\t' else ' ' for c in text)
                                            text = ' '.join(text.split())
                                            if len(text) > 50 and sum(1 for c in text if c.isalpha() or c.isdigit() or c in ' \n') / len(text) > 0.5:
                                                text_parts.append(text)
                                                break
                                        except:
                                            continue
                                    if text_parts:
                                        break
                                except Exception as e:
                                    logger.debug(f"Failed to extract from {table_name} stream: {e}")

                    ole.close()

                    if text_parts:
                        return {
                            "type": "text",
                            "content": '\n'.join(text_parts)
                        }

                    # If extraction failed, return message
                    return {
                        "type": "unknown",
                        "message": f"无法提取 .doc 文件的文本内容。建议转换为 .docx 格式以获得更好的预览效果。",
                        "url": f"/api/files/content/{file_path.lstrip('/')}" if file_path.startswith('/') else f"/api/files/content/{file_path}"
                    }

                except Exception as e:
                    logger.error(f"Error extracting text from .doc file {file_path}: {str(e)}")
                    return {
                        "type": "unknown",
                        "message": f"读取 .doc 文件失败: {str(e)}。建议转换为 .docx 格式。",
                        "url": f"/api/files/content/{file_path.lstrip('/')}" if file_path.startswith('/') else f"/api/files/content/{file_path}"
                    }

            else:
                # For unsupported file types, return a message indicating the file type
                file_size = path_obj.stat().st_size

                # Provide a download URL that serves the file through the API
                # Ensure proper URL formatting with path separator
                api_url = f"/api/files/content/{file_path.lstrip('/')}" if file_path.startswith('/') else f"/api/files/content/{file_path}"

                return {
                    "type": "unknown",
                    "message": f"File type '{file_extension}' not supported for preview. Size: {file_size} bytes.",
                    "url": api_url  # Provide API URL for download
                }

        except HTTPException:
            # Re-raise HTTP exceptions as-is
            raise
        except Exception as e:
            logger.error(f"Error previewing file {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error previewing file: {str(e)}")

    # ========== Annotations API ==========

    def _resolve_annotation_storage(file_path: str) -> tuple[Path, Path, str]:
        """Resolve a physical file path to its shared logical-file annotation JSON."""
        input_root = Path(kng_instance.input_dir).resolve()
        path_obj = (input_root / file_path.lstrip('/')).resolve()
        if path_obj != input_root and input_root not in path_obj.parents:
            raise HTTPException(status_code=400, detail="Invalid file path")
        if not path_obj.exists() or not path_obj.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {path_obj}")

        relative_path = path_obj.relative_to(input_root)
        school_key = relative_path.parts[0] if len(relative_path.parts) > 1 else "root"
        logical_file_key = f"{school_key}/{path_obj.name}"
        key_hash = hashlib.sha256(logical_file_key.encode("utf-8")).hexdigest()
        annotation_dir = Path(kng_instance.data_dir) / "kng_annotations"
        annotation_file = annotation_dir / f"{key_hash}.json"
        return path_obj, annotation_file, logical_file_key

    def _read_annotation_data(annotation_file: Path) -> list[dict]:
        """Read both the shared v2 format and legacy list-only annotation files."""
        with open(annotation_file, 'r', encoding='utf-8') as file:
            data = json.load(file)
        return data.get("annotations", []) if isinstance(data, dict) else data

    @api.post("/annotations/save")
    async def save_annotations(request: Request):
        """Replace only the current user's annotations for one logical file."""
        try:
            user = _current_user(request)
            body = await request.json()
            file_path = body.get('file_path', '')
            annotations = body.get('annotations', [])

            if not file_path:
                raise HTTPException(status_code=400, detail="file_path is required")

            if not isinstance(annotations, list):
                raise HTTPException(status_code=400, detail="annotations must be a list")
            path_obj, _, logical_file_key = _resolve_annotation_storage(file_path)
            changes = get_auth_db().replace_user_annotations(
                logical_file_key, path_obj.name, user["id"], annotations
            )
            if any(
                changes[key] > 0
                for key in ("added_count", "removed_count", "updated_count")
            ):
                activity_changes = {
                    key: changes[key]
                    for key in ("added_count", "removed_count", "updated_count")
                    if changes[key] > 0
                }
                activity_changes["current_count"] = changes["current_count"]
                _record_user_activity(
                    user,
                    "annotation_save",
                    target_type="file",
                    target_id=logical_file_key,
                    content=activity_changes,
                    deduplicate=True,
                    accumulate_counts=True,
                )

            return {
                "success": True,
                "message": "Annotations saved",
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error saving annotations: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error saving annotations: {str(e)}")

    @api.get("/annotations/load")
    async def load_annotations(request: Request, file_path: str = "/"):
        """加载文件的标注数据"""
        try:
            user = _current_user(request)
            if not file_path:
                raise HTTPException(status_code=400, detail="file_path is required")

            path_obj, annotation_file, logical_file_key = _resolve_annotation_storage(file_path)

            # Import old shared/sidecar JSON once as read-only historical annotations.
            source_file = annotation_file
            if not source_file.exists():
                source_file = path_obj.parent / f"{path_obj.name}.annotations.json"
            if source_file.exists():
                get_auth_db().import_legacy_annotations(
                    logical_file_key,
                    path_obj.name,
                    _read_annotation_data(source_file),
                )
            annotations = get_auth_db().list_annotations(
                logical_file_key,
                user["id"],
                bool(user["show_other_annotations"]),
            )

            return {
                "success": True,
                "annotations": annotations,
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error loading annotations: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error loading annotations: {str(e)}")

    @api.post("/annotations/delete")
    async def delete_annotation(request: Request):
        """Delete an annotation only when it belongs to the current user."""
        try:
            user = _current_user(request)
            body = await request.json()
            file_path = body.get('file_path', '')
            annotation_id = body.get('annotation_id')

            if not file_path:
                raise HTTPException(status_code=400, detail="file_path is required")
            if annotation_id is None:
                raise HTTPException(status_code=400, detail="annotation_id is required")

            _, _, logical_file_key = _resolve_annotation_storage(file_path)
            deleted, remaining_count = get_auth_db().delete_annotation(
                logical_file_key, str(annotation_id), user["id"]
            )
            if not deleted:
                raise HTTPException(
                    status_code=403,
                    detail="只能删除自己创建的标注",
                )
            _record_user_activity(
                user,
                "annotation_save",
                target_type="file",
                target_id=logical_file_key,
                content={
                    "removed_count": 1,
                    "current_count": remaining_count,
                },
                deduplicate=True,
                accumulate_counts=True,
            )

            return {
                "success": True,
                "message": "Annotation deleted successfully"
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error deleting annotation: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting annotation: {str(e)}")

    @api.get("/files/content/{file_path:path}")
    async def get_file_content(file_path: str = "/"):
        """
        Serve file content through the API.
        This endpoint serves file content to be used in web pages (images, PDFs, etc.)
        Args:
            file_path (str): The path to the file to serve
        Returns:
            File content with appropriate MIME type
        Raises:
            HTTPException: If an error occurs while reading the file (500) or file not found (404)
        """
        try:
            from pathlib import Path
            from fastapi.responses import FileResponse
            import mimetypes

            # Resolve the full file path
            path_obj = Path(kng_instance.input_dir) / file_path.lstrip('/')

            if not path_obj.exists():
                raise HTTPException(status_code=404, detail=f"File not found: {path_obj}")

            if path_obj.is_dir():
                raise HTTPException(status_code=400, detail="Cannot serve directory content")

            # Determine the MIME type based on file extension
            mime_type, _ = mimetypes.guess_type(str(path_obj))
            if mime_type is None:
                mime_type = 'application/octet-stream'  # Default binary type

            # Return the file with the appropriate MIME type
            return FileResponse(
                path=str(path_obj),
                media_type=mime_type,
                # filename=path_obj.name,
            )

        except HTTPException:
            # Re-raise HTTP exceptions as-is
            raise
        except Exception as e:
            logger.error(f"Error serving file content {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error serving file content: {str(e)}")
  
    # ========== File Management Operations ==========

    @api.post("/files/upload/{file_path:path}")
    async def upload_file(request: Request, file_path: str):
        """Upload a file to the specified directory."""
        from fastapi import UploadFile
        import shutil
        try:
            form = await request.form()
            upload_file: UploadFile = form.get("file")
            if not upload_file:
                raise HTTPException(status_code=400, detail="No file provided")

            dest_dir = Path(kng_instance.input_dir) / file_path.lstrip('/')
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path = dest_dir / upload_file.filename

            with open(dest_path, "wb") as f:
                shutil.copyfileobj(upload_file.file, f)

            return JSONResponse({"message": "File uploaded successfully", "path": str(dest_path)})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error uploading file: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error uploading file: {str(e)}")

    @api.delete("/files/delete/{file_path:path}")
    async def delete_file(file_path: str):
        """Delete a file or directory at the specified path."""
        import shutil
        try:
            target = Path(kng_instance.input_dir) / file_path.lstrip('/')
            if not target.exists():
                raise HTTPException(status_code=404, detail=f"Path not found: {file_path}")
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            # Clean up file tags after successful deletion
            try:
                rel_path = file_path.lstrip('/')
                kng_instance.remove_file_tags(rel_path)
            except Exception as tag_err:
                logger.warning(f"Failed to clean up tags for deleted file {file_path}: {tag_err}")
            return JSONResponse({"message": "Deleted successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error deleting {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting: {str(e)}")

    @api.post("/files/mkdir/{dir_path:path}")
    async def make_directory(dir_path: str):
        """Create a directory at the specified path."""
        try:
            target = Path(kng_instance.input_dir) / dir_path.lstrip('/')
            target.mkdir(parents=True, exist_ok=True)
            return JSONResponse({"message": "Directory created successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error creating directory {dir_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error creating directory: {str(e)}")

    @api.post("/files/move")
    async def move_file(request: Request):
        """Move a file or directory. Body: { "src": "path", "dst": "path" }"""
        import shutil
        try:
            data = await request.json()
            src = data.get("src")
            dst = data.get("dst")
            if not src or not dst:
                raise HTTPException(status_code=400, detail="src and dst are required")
            src_path = Path(kng_instance.input_dir) / src.lstrip('/')
            dst_path = Path(kng_instance.input_dir) / dst.lstrip('/')
            if not src_path.exists():
                raise HTTPException(status_code=404, detail=f"Source not found: {src}")
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_path), str(dst_path))
            # Move file tags after successful move
            try:
                old_rel = src.lstrip('/')
                new_rel = dst.lstrip('/')
                kng_instance.rename_file_tags(old_rel, new_rel)
            except Exception as tag_err:
                logger.warning(f"Failed to move tags for {src} -> {dst}: {tag_err}")
            return JSONResponse({"message": "Moved successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error moving file: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error moving: {str(e)}")

    @api.post("/files/copy")
    async def copy_file(request: Request):
        """Copy a file or directory. Body: { "src": "path", "dst": "path" }"""
        import shutil
        try:
            data = await request.json()
            src = data.get("src")
            dst = data.get("dst")
            if not src or not dst:
                raise HTTPException(status_code=400, detail="src and dst are required")
            src_path = Path(kng_instance.input_dir) / src.lstrip('/')
            dst_path = Path(kng_instance.input_dir) / dst.lstrip('/')
            if not src_path.exists():
                raise HTTPException(status_code=404, detail=f"Source not found: {src}")
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            if src_path.is_dir():
                shutil.copytree(str(src_path), str(dst_path))
            else:
                shutil.copy2(str(src_path), str(dst_path))
            return JSONResponse({"message": "Copied successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error copying file: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error copying: {str(e)}")

    @api.post("/files/rename")
    async def rename_file(request: Request):
        """Rename a file or directory. Body: { "path": "path/to/item", "new_name": "newname" }"""
        try:
            data = await request.json()
            path = data.get("path")
            new_name = data.get("new_name")
            if not path or not new_name:
                raise HTTPException(status_code=400, detail="path and new_name are required")
            src_path = Path(kng_instance.input_dir) / path.lstrip('/')
            dst_path = src_path.parent / new_name
            if not src_path.exists():
                raise HTTPException(status_code=404, detail=f"Path not found: {path}")
            src_path.rename(dst_path)
            # Move file tags after successful rename
            try:
                old_rel = path.lstrip('/')
                new_rel = str(Path(old_rel).parent / new_name) if str(Path(old_rel).parent) != '.' else new_name
                kng_instance.rename_file_tags(old_rel, new_rel)
            except Exception as tag_err:
                logger.warning(f"Failed to move tags for rename {path} -> {new_name}: {tag_err}")
            return JSONResponse({"message": "Renamed successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error renaming: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error renaming: {str(e)}")

    # ==================== File Tags Management ====================

    @api.get("/files/tags")
    async def get_all_file_tags():
        """Get all file tags.

        Returns:
            { "tags": { "file_path": ["tag1", "tag2"], ... } }
        """
        try:
            tags = kng_instance.load_file_tags()
            return {"tags": tags}
        except Exception as e:
            logger.error(f"Error loading file tags: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error loading file tags: {str(e)}")

    @api.get("/files/{file_path:path}/tags")
    async def get_file_tags(file_path: str):
        """Get tags for a specific file.

        Args:
            file_path: Path to the file (relative to input_dir)

        Returns:
            { "tags": ["tag1", "tag2"] }
        """
        try:
            rel_path = file_path.lstrip('/')
            tags = kng_instance.get_file_tags(rel_path)
            return {"tags": tags}
        except Exception as e:
            logger.error(f"Error getting tags for {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting file tags: {str(e)}")

    @api.post("/files/{file_path:path}/tags")
    async def set_file_tags(file_path: str, request: Request):
        """Set tags for a file.

        Args:
            file_path: Path to the file (relative to input_dir)

        Body:
            { "tags": ["tag1", "tag2"] }

        Returns:
            { "success": true, "tags": [...] }
        """
        try:
            data = await request.json()
            tags = data.get("tags")
            if tags is None or not isinstance(tags, list):
                raise HTTPException(status_code=400, detail="tags must be a list of strings")
            rel_path = file_path.lstrip('/')
            kng_instance.set_file_tags(rel_path, tags)
            return {"success": True, "tags": tags}
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error setting tags for {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error setting file tags: {str(e)}")

    @api.delete("/files/{file_path:path}/tags")
    async def delete_file_tags(file_path: str):
        """Remove tags for a file.

        Args:
            file_path: Path to the file (relative to input_dir)

        Returns:
            { "success": true }
        """
        try:
            rel_path = file_path.lstrip('/')
            kng_instance.remove_file_tags(rel_path)
            return {"success": True}
        except Exception as e:
            logger.error(f"Error removing tags for {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error removing file tags: {str(e)}")

    @api.post("/files/{file_path:path}/generate-tags")
    async def generate_file_tags(file_path: str):
        """Auto-generate tags for a file using LLM.

        Args:
            file_path: Path to the file (relative to input_dir)

        Returns:
            { "tags": ["tag1", "tag2", ...] }
        """
        try:
            rel_path = file_path.lstrip('/')
            tags = await kng_instance.generate_tags_for_file(rel_path)
            return {"tags": tags}
        except ValueError as e:
            logger.warning(f"Cannot generate tags for {file_path}: {str(e)}")
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            logger.error(f"Error generating tags for {file_path}: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error generating file tags: {str(e)}")

    # ==================== End File Tags Management ====================

    @api.get("/documents/list")
    async def get_documents(request: Request):
        """
        Get documents with optional status filter

        Query parameters:
        - status: Filter by document status (pending, processing, processed, failed, preprocessed)

        Returns:
            List of documents with their metadata
        """
        try:
            status_param = request.query_params.get("status", "")
            status = DocStatus(status_param.lower()) if status_param else None
            documents_with_ids = await kng_instance.get_documents(
                status=status,
            )
            # Convert documents to response format
            doc_responses = []
            for doc_id, doc in documents_with_ids.items():
                doc_responses.append(
                    {
                        "id": doc_id,
                        "content_summary": doc.content_summary,
                        "content_length": doc.content_length,
                        "status": doc.status,
                        "created_at": format_datetime(doc.created_at),
                        "updated_at": format_datetime(doc.updated_at),
                        "track_id": doc.track_id,
                        "chunks_count": doc.chunks_count,
                        "error_msg": doc.error_msg,
                        "metadata": doc.metadata,
                        "file_path": doc.file_path,
                    }
                )

            return {
                "documents": doc_responses,
            }
        except HTTPException:
            raise
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Error getting documents: {error_msg}")
            logger.error(traceback.format_exc())
            # Return 503 Service Unavailable if initialization is not complete
            if "not initialized" in error_msg.lower():
                raise HTTPException(
                    status_code=503,
                    detail="Service is still initializing. Please wait and try again."
                )
            raise HTTPException(status_code=500, detail=error_msg)

    @api.route("/v1/chats_openai/{chat_id}/chat/completions", methods=["POST"])
    async def openai_chat_completions(request: Request):
        try:
            json_data = await request.json()
            messages = json_data["messages"]
            system_prompt = None
            for msg in messages:
                if msg["role"] == "system":
                    system_prompt = msg["content"]
                    break
            messages = [msg for msg in messages if msg["role"] != "system"]
            messages = _strip_thinking_from_messages(messages)
            question = messages[-1]["content"] if messages else ""
            conversation_history = messages[:-1] if len(messages) > 1 else None
            stream = json_data.get("stream", False)
            model = json_data.get("model", "kng")
            knowledge_source = json_data.get("knowledge_source", "kg")
            mode = json_data.get("mode", "hybrid")
            retrieval_mode = str(json_data.get("retrieval_mode", "semantic")).lower()
            if retrieval_mode not in {"semantic", "exact", "expanded"}:
                retrieval_mode = "semantic"

            # Additional QueryParam fields
            top_k = json_data.get("top_k")
            chunk_top_k = json_data.get("chunk_top_k")
            response_type = json_data.get("response_type")
            user_prompt = json_data.get("user_prompt")
            enable_rerank = json_data.get("enable_rerank")
            hl_keywords = json_data.get("hl_keywords")
            ll_keywords = json_data.get("ll_keywords")
            max_entity_tokens = json_data.get("max_entity_tokens")
            max_relation_tokens = json_data.get("max_relation_tokens")
            max_total_tokens = json_data.get("max_total_tokens")
            only_need_context = json_data.get("only_need_context")
            include_references = json_data.get("include_references")
            file_paths = json_data.get("file_paths")  # Selected files for filtering
            analysis_type = json_data.get("analysis_type")
            include_self_assessment_reports = json_data.get("include_self_assessment_reports", True)
            use_all_file_chunks = bool(json_data.get("use_all_file_chunks", False))

            # Exact matching is a local-material feature. It deliberately does not
            # fall back to web or semantic retrieval when the phrase has no match.
            if retrieval_mode == "exact":
                knowledge_source = "kg"
            else:
                # "Related" means semantic chunk retrieval, while "expanded"
                # runs several semantic chunk queries. KG hybrid retrieval can
                # return broad entities without any source chunk, which makes
                # these UI modes noisy and impossible to cite.
                mode = "naive"

            if not include_self_assessment_reports and isinstance(file_paths, list):
                file_paths = [
                    file_path
                    for file_path in file_paths
                    if not _is_in_directory_matching(file_path, "自评报告")
                ]
            if isinstance(file_paths, list):
                ignored_xlsx_paths = {
                    path.replace("\\", "/").lstrip("/")
                    for path in kng_instance.get_ignored_xlsx_file_paths()
                }
                file_paths = [
                    file_path
                    for file_path in file_paths
                    if file_path.replace("\\", "/").lstrip("/") not in ignored_xlsx_paths
                ]

            # Decision-support and risk-warning templates are owned by the backend.
            # Only these explicit analysis requests receive dynamically matched
            # evaluation-point details; ordinary chat behavior remains unchanged.
            if analysis_type in {"decision", "risk"}:
                question = build_analysis_prompt(
                    analysis_type=analysis_type,
                    file_paths=file_paths if isinstance(file_paths, list) else [],
                    excel_files=getattr(
                        kng_instance,
                        "get_evaluation_point_excel_files",
                        lambda: [],
                    )(),
                    project_root=Path(__file__).resolve().parent,
                )

            # When scan is "chunk only" (skip_entity_extraction), there is no knowledge graph.
            # Override mode to "naive" (chunk retrieval) if user hasn't explicitly chosen one,
            # otherwise the KG query returns empty results.
            skip_entity = kng_instance._last_scan_config.get("skip_entity_extraction", False)
            if skip_entity and knowledge_source == "kg" and mode != "naive":
                logger.info("Chunk-only scan detected, overriding query mode to naive")
                mode = "naive"

            chatcmpl_id = f"chatcmpl-{uuid.uuid4().hex.replace('-', '')}"

            # Route any unscoped chat request, regardless of retrieval mode/source.
            # Explicit file scopes and analysis jobs are treated as a clear request
            # to use the selected materials and therefore bypass classification.
            should_skip_retrieval = False
            if not file_paths and not analysis_type and not use_all_file_chunks:
                route = await _route_chat_retrieval(
                    question,
                    knowledge_source=knowledge_source,
                    retrieval_mode=retrieval_mode,
                    model_func=kng_instance.rag.lightrag.llm_model_func,
                )
                should_skip_retrieval = route == "direct"
            if should_skip_retrieval:
                logger.info(
                    "Skipping retrieval after query routing (source=%s, mode=%s)",
                    knowledge_source,
                    retrieval_mode,
                )
                direct_instruction = (
                    "你是 KnG 知识库智能助手。当前消息经路由判断无需使用用户选择的"
                    "检索源。请直接回答，不要声称已经检索资料或网络，也不要编造具体"
                    "材料内容。若用户询问能力，可以说明你能基于本地知识库进行相关、"
                    "精准和扩展检索，并依据材料回答问题。"
                )
                direct_system_prompt = (
                    f"{system_prompt}\n\n{direct_instruction}"
                    if system_prompt
                    else direct_instruction
                )
                use_llm_func = kng_instance.rag.lightrag.llm_model_func
                from functools import partial

                use_llm_func = partial(use_llm_func, _priority=8)
                if stream:
                    response_iter = await use_llm_func(
                        question,
                        system_prompt=direct_system_prompt,
                        history_messages=conversation_history,
                        stream=True,
                    )
                    return StreamingResponse(
                        _sse_event_generator(
                            chatcmpl_id, model, None, response_iter
                        ),
                        media_type="text/event-stream",
                    )

                final_response = await use_llm_func(
                    question,
                    system_prompt=direct_system_prompt,
                    history_messages=conversation_history,
                    stream=False,
                )
                if not isinstance(final_response, str):
                    final_response = str(final_response)
                return JSONResponse(
                    {
                        "id": chatcmpl_id,
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": final_response,
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "retrieval_skipped": True,
                    }
                )

            # Rewrite once for retrieval only. Exact matching and direct
            # full-file analysis deliberately keep the user's literal query.
            retrieval_query = question.strip()
            need_graph = False
            if (
                retrieval_mode != "exact"
                and not analysis_type
                and not use_all_file_chunks
            ):
                rewrite_result = await rewrite_query_with_route(
                    question,
                    model_func=kng_instance.rag.lightrag.llm_model_func,
                    retrieval_mode=retrieval_mode,
                    conversation_history=conversation_history,
                )
                retrieval_query = rewrite_result.query
                need_graph = (
                    rewrite_result.need_graph
                    and knowledge_source in {"kg", "both"}
                    and not skip_entity
                )

            # Use aquery_llm to get both context data and LLM response
            from lightrag import QueryParam
            qp_kwargs = {"mode": mode, "stream": stream, "conversation_history": conversation_history, "knowledge_source": knowledge_source}
            if retrieval_query != question.strip():
                qp_kwargs["original_query"] = question
            if top_k is not None:
                qp_kwargs["top_k"] = top_k
            if chunk_top_k is not None:
                qp_kwargs["chunk_top_k"] = chunk_top_k
            if response_type is not None:
                qp_kwargs["response_type"] = response_type
            if user_prompt is not None:
                qp_kwargs["user_prompt"] = user_prompt
            if enable_rerank is not None:
                qp_kwargs["enable_rerank"] = enable_rerank
            if hl_keywords is not None:
                qp_kwargs["hl_keywords"] = hl_keywords
            if ll_keywords is not None:
                qp_kwargs["ll_keywords"] = ll_keywords
            if max_entity_tokens is not None:
                qp_kwargs["max_entity_tokens"] = max_entity_tokens
            if max_relation_tokens is not None:
                qp_kwargs["max_relation_tokens"] = max_relation_tokens
            if max_total_tokens is not None:
                qp_kwargs["max_total_tokens"] = max_total_tokens
            if only_need_context is not None:
                qp_kwargs["only_need_context"] = only_need_context
            if include_references is not None:
                qp_kwargs["include_references"] = include_references
            if not include_self_assessment_reports:
                qp_kwargs["excluded_file_path_keywords"] = ["自评报告"]
            qp_kwargs["excluded_file_paths"] = kng_instance.get_ignored_xlsx_file_paths()
            query_param = QueryParam(**qp_kwargs)

            if retrieval_mode == "exact":
                exact_phrase = question.strip()
                normalized_requested_paths: set[str] = set()
                normalized_requested_basenames: set[str] = set()
                requested_logical_materials: set[str] = set()
                if isinstance(file_paths, list):
                    for file_path in file_paths:
                        normalized_path = _normalize_index_file_path(file_path)
                        normalized_requested_paths.add(normalized_path)
                        normalized_requested_basenames.add(
                            _index_file_basename(normalized_path)
                        )
                        requested_logical_materials.add(
                            _logical_material_key(normalized_path)
                        )

                excluded_paths = {
                    _normalize_index_file_path(path)
                    for path in query_param.excluded_file_paths
                }

                def _is_exact_match_candidate(chunk: dict) -> bool:
                    chunk_file_path = str(chunk.get("file_path") or "")
                    normalized_chunk_path = _normalize_index_file_path(
                        chunk_file_path
                    )
                    if normalized_chunk_path in excluded_paths:
                        return False
                    if (
                        query_param.excluded_file_path_keywords
                        and any(
                            _is_in_directory_matching(chunk_file_path, keyword)
                            for keyword in query_param.excluded_file_path_keywords
                        )
                    ):
                        return False
                    if normalized_requested_paths:
                        chunk_basename = _index_file_basename(
                            normalized_chunk_path
                        )
                        return (
                            normalized_chunk_path in normalized_requested_paths
                            or (
                                _logical_material_key(normalized_chunk_path)
                                in requested_logical_materials
                            )
                            or (
                                normalized_chunk_path == chunk_basename
                                and chunk_basename in normalized_requested_basenames
                            )
                        )
                    return True

                try:
                    exact_limit = int(
                        chunk_top_k
                        or top_k
                        or query_param.chunk_top_k
                        or query_param.top_k
                        or 10
                    )
                except (TypeError, ValueError):
                    exact_limit = 10
                exact_limit = max(1, min(exact_limit, 100))
                exact_candidate_limit = exact_limit * 4

                try:
                    exact_candidates = await search_bm25_chunks(
                        kng_instance.rag.lightrag,
                        exact_phrase,
                        top_k=exact_candidate_limit,
                        candidate_predicate=_is_exact_match_candidate,
                    )
                except Exception as exc:
                    logger.warning(
                        "Exact retrieval BM25 candidate search failed: %s", exc
                    )
                    exact_candidates = []

                # Keep a compatibility fallback for storage backends that do
                # not expose text_chunks. The shared similarity threshold
                # remains authoritative, so weak semantic candidates cannot
                # create false hits.
                if not exact_candidates:
                    try:
                        chunks_vdb = kng_instance.rag.lightrag.chunks_vdb
                        exact_candidates = (
                            await chunks_vdb.query(
                                exact_phrase,
                                top_k=exact_candidate_limit,
                            )
                            if chunks_vdb
                            else []
                        )
                    except Exception as exc:
                        logger.warning(
                            "Exact retrieval vector fallback failed: %s", exc
                        )
                        exact_candidates = []

                exact_chunks = select_exact_chunks(
                    exact_candidates,
                    exact_phrase,
                    exact_limit,
                    _is_exact_match_candidate,
                )
                exact_data, exact_school_scopes = filter_retrieval_data_by_school_scope(
                    {
                        "entities": [],
                        "relationships": [],
                        "chunks": exact_chunks,
                        "references": [],
                    },
                    question,
                )
                if exact_school_scopes:
                    logger.info(
                        "Exact retrieval constrained to school scope(s): %s",
                        exact_school_scopes,
                    )
                    exact_chunks = exact_data["chunks"]
                    exact_references = exact_data["references"]
                else:
                    exact_references, exact_chunks = attach_chunk_references(
                        exact_chunks
                    )

                if exact_chunks:
                    exact_context = "\n\n".join(
                        f"[材料：{chunk.get('file_path', '')}]\n{chunk.get('content', '')}"
                        for chunk in exact_chunks
                    )
                    llm_prompt = f"""请仅依据下列与用户输入达到精准匹配阈值的材料片段回答。
候选片段可能因用户输入有少量错别字而不是逐字一致；不要使用仅语义相关但未达到精准匹配阈值的其他材料。如片段不足以回答，请明确说明。

用户检索内容：{exact_phrase}

材料片段：
{exact_context}

用户问题：{question}"""
                else:
                    llm_prompt = f"""未在已索引材料中找到与以下内容达到精准匹配阈值的片段：{exact_phrase}
请直接告知用户未找到足够匹配的材料，不要改用相关检索。

用户问题：{question}"""

                use_llm_func = query_param.model_func or kng_instance.rag.lightrag.llm_model_func
                from functools import partial
                use_llm_func = partial(use_llm_func, _priority=8)
                context_data = {
                    "entities": [],
                    "relationships": [],
                    "chunks": exact_chunks,
                    "references": exact_references,
                } if exact_chunks else None

                if stream:
                    response_iter = await use_llm_func(
                        llm_prompt,
                        system_prompt=system_prompt,
                        history_messages=[],
                        stream=True,
                    )
                    return StreamingResponse(
                        _sse_event_generator(chatcmpl_id, model, context_data, response_iter),
                        media_type="text/event-stream",
                    )

                final_response = await use_llm_func(
                    llm_prompt,
                    system_prompt=system_prompt,
                    history_messages=[],
                    stream=False,
                )
                if not isinstance(final_response, str):
                    final_response = str(final_response)
                response_data = {
                    "id": chatcmpl_id,
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": final_response},
                        "finish_reason": "stop",
                    }],
                }
                if context_data:
                    response_data["context"] = context_data
                return JSONResponse(response_data)

            # If file_paths is provided, use filtered query approach
            if file_paths is not None and isinstance(file_paths, list):
                if len(file_paths) == 0:
                    # No files selected → bypass mode (no knowledge base retrieval)
                    logger.info("No files selected, using bypass mode")
                    use_llm_func = query_param.model_func or kng_instance.rag.lightrag.llm_model_func
                    from functools import partial
                    use_llm_func = partial(use_llm_func, _priority=8)

                    if stream:
                        response_iter = await use_llm_func(
                            question,
                            system_prompt=system_prompt,
                            history_messages=conversation_history,
                            stream=True,
                        )
                        return StreamingResponse(
                            _sse_event_generator(chatcmpl_id, model, None, response_iter),
                            media_type="text/event-stream"
                        )
                    else:
                        final_response = await use_llm_func(
                            question,
                            system_prompt=system_prompt,
                            history_messages=conversation_history,
                            stream=False,
                        )
                        if type(final_response) is not str:
                            final_response = str(final_response)
                        return JSONResponse({
                            "id": chatcmpl_id,
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": model,
                            "choices": [{
                                "index": 0,
                                "message": {"role": "assistant", "content": final_response},
                                "finish_reason": "stop"
                            }]
                        })

                import os as _os

                # Normalize file_paths for matching (strip leading /, normalize separators)
                normalized_file_paths = set()
                normalized_file_basenames = set()
                requested_logical_materials = set()
                for fp in file_paths:
                    normalized_fp = _normalize_index_file_path(fp)
                    normalized_file_paths.add(normalized_fp)
                    normalized_file_basenames.add(
                        _index_file_basename(normalized_fp)
                    )
                    requested_logical_materials.add(
                        _logical_material_key(normalized_fp)
                    )

                logger.info(f"Filtering query results to files: {normalized_file_paths}")

                # === FIX: 当 file_paths 非空时，绕过语义搜索，直接按 file_path 拉取所有 chunks ===
                # 原因：决策辅助/风险预警使用的固定分析指令（如"请对以下材料进行决策辅助分析"）
                # 与文件实际内容在语义上不相关，aquery_data 的语义检索会返回空结果，
                # 导致 LLM 收不到任何上下文。修复方式：直接按 file_path 拉取这些文件的所有 chunks。
                raw_data: dict = {}
                try:
                    chunks_vdb = kng_instance.rag.lightrag.chunks_vdb
                    all_chunks_raw = await chunks_vdb.get_all() if chunks_vdb else []
                except Exception as e:
                    logger.warning(f"Failed to read chunks_vdb: {e}")
                    all_chunks_raw = []

                def _path_matches(chunk_file_path: str) -> bool:
                    """Check if chunk file_path matches any of the requested file paths.
                    Tries exact match first, then basename match (for use_full_path=False).
                    """
                    if not chunk_file_path:
                        return False
                    normalized_chunk = _normalize_index_file_path(
                        chunk_file_path
                    )
                    # Exact match
                    if normalized_chunk in normalized_file_paths:
                        return True
                    # The same material may be physically copied into several
                    # indicator directories while only one copy is indexed.
                    # Resolve such copies by school + canonical filename.
                    if (
                        _logical_material_key(normalized_chunk)
                        in requested_logical_materials
                    ):
                        return True
                    # Basename fallback is only safe when the indexed metadata
                    # contains no directory. Otherwise two directories containing
                    # the same filename would leak into each other's file scope.
                    chunk_basename = _index_file_basename(normalized_chunk)
                    if (
                        normalized_chunk == chunk_basename
                        and chunk_basename in normalized_file_basenames
                    ):
                        return True
                    return False

                if not use_all_file_chunks:
                    try:
                        scoped_limit = int(chunk_top_k or top_k or 20)
                    except (TypeError, ValueError):
                        scoped_limit = 20
                    scoped_limit = max(1, min(scoped_limit, 100))
                    # Expanded retrieval has twice the evidence capacity of
                    # related retrieval (up to the API-wide 100 chunk cap).
                    expanded_scoped_limit = min(scoped_limit * 2, 100)
                    route_candidate_limit = min(scoped_limit * 4, 100)
                    fusion_candidate_limit = (
                        min(route_candidate_limit * 2, 100)
                        if retrieval_mode == "expanded"
                        else route_candidate_limit
                    )

                    async def _enrich_scoped_chunk(chunk: dict) -> dict:
                        chunk_copy = dict(chunk)
                        chunk_id = (
                            chunk.get("chunk_id")
                            or chunk.get("__id__")
                            or chunk.get("id")
                            or chunk.get("_id")
                            or ""
                        )
                        chunk_copy["chunk_id"] = chunk_id
                        chunk_copy["_id"] = chunk_id
                        chunk_copy["id"] = chunk_id
                        if chunk_id and (
                            not chunk_copy.get("content")
                            or not chunk_copy.get("file_path")
                            or not chunk_copy.get("page_number")
                        ):
                            try:
                                text_chunks_db = kng_instance.rag.lightrag.text_chunks
                                chunk_data = (
                                    await text_chunks_db.get_by_id(chunk_id)
                                    if text_chunks_db
                                    else None
                                )
                                if chunk_data:
                                    for field in ("content", "file_path", "page_number"):
                                        if not chunk_copy.get(field) and chunk_data.get(field):
                                            chunk_copy[field] = chunk_data[field]
                            except Exception as exc:
                                logger.debug(
                                    "Failed to enrich scoped chunk %s: %s",
                                    chunk_id,
                                    exc,
                                )
                        return chunk_copy

                    async def _retrieve_scoped_semantic_chunks(
                        search_query: str,
                        candidate_limit: int,
                    ) -> list[dict]:
                        if not chunks_vdb or not all_chunks_raw:
                            return []
                        try:
                            # Request the complete ranked list before applying the file
                            # scope. This prevents globally popular chunks from pushing
                            # every selected-file result out of a small global top-k.
                            ranked_chunks = await chunks_vdb.query(
                                search_query,
                                top_k=max(len(all_chunks_raw), candidate_limit),
                            )
                        except Exception as exc:
                            logger.warning(
                                "Scoped semantic retrieval failed for %r: %s",
                                search_query,
                                exc,
                            )
                            return []

                        scoped_chunks: list[dict] = []
                        for chunk in ranked_chunks:
                            enriched = await _enrich_scoped_chunk(chunk)
                            if _path_matches(enriched.get("file_path") or ""):
                                scoped_chunks.append(enriched)
                                if len(scoped_chunks) >= candidate_limit:
                                    break
                        return scoped_chunks

                    scoped_queries = [retrieval_query]
                    if retrieval_mode == "expanded":
                        use_llm_func = (
                            query_param.model_func
                            or kng_instance.rag.lightrag.llm_model_func
                        )
                        from functools import partial
                        use_llm_func = partial(use_llm_func, _priority=8)
                        expansion_prompt = f"""请为下面的问题生成用于知识库检索的扩展查询。
要求：
1. 只扩展同义表达、全称、缩写和同一事项的规范表述，不要扩展到邻近概念，不要回答问题；
2. 每个查询都必须保留原问题的核心主体、核心事项、人名、机构名、数字、年份和限定条件；
3. 生成 2 到 4 个简洁、互补但含义等价的查询表达；
4. 只输出 JSON，格式为 {{"queries": ["查询1", "查询2"]}}。

原始问题：{retrieval_query}"""
                        try:
                            expansion_response = await use_llm_func(
                                expansion_prompt,
                                system_prompt="你是检索查询扩展器，只输出符合要求的 JSON。",
                                history_messages=[],
                                stream=False,
                            )
                            scoped_queries = _parse_expanded_queries(
                                expansion_response,
                                retrieval_query,
                                max_queries=5,
                            )
                        except Exception as exc:
                            logger.warning(
                                "Scoped expanded query generation failed; "
                                "falling back to semantic retrieval: %s",
                                exc,
                            )

                    scoped_recall_tasks = [
                        _retrieve_scoped_semantic_chunks(
                            scoped_query, route_candidate_limit
                        )
                        for scoped_query in scoped_queries
                    ]
                    bm25_task_index = None
                    if retrieval_mode in {"semantic", "expanded"}:
                        bm25_task_index = len(scoped_recall_tasks)
                        scoped_recall_tasks.append(
                            search_bm25_chunks(
                                kng_instance.rag.lightrag,
                                (
                                    retrieval_query
                                    if retrieval_mode == "semantic"
                                    else question
                                ),
                                top_k=route_candidate_limit,
                                candidate_predicate=lambda chunk: _path_matches(
                                    str(chunk.get("file_path") or "")
                                ),
                            )
                        )
                    graph_task_index = None
                    if need_graph:
                        graph_task_index = len(scoped_recall_tasks)
                        scoped_recall_tasks.append(
                            _retrieve_graph_route(
                                kng_instance.rag.lightrag,
                                retrieval_query,
                                query_param,
                                candidate_limit=route_candidate_limit,
                            )
                        )
                    scoped_recall_results = await asyncio.gather(
                        *scoped_recall_tasks,
                        return_exceptions=True,
                    )
                    scoped_query_results = [
                        result if isinstance(result, list) else []
                        for result in scoped_recall_results[: len(scoped_queries)]
                    ]
                    scoped_routes = [
                        {
                            "data": {
                                "entities": [],
                                "relationships": [],
                                "chunks": chunks,
                                "references": [],
                            }
                        }
                        for chunks in scoped_query_results
                    ]
                    if bm25_task_index is not None:
                        bm25_result = scoped_recall_results[bm25_task_index]
                        scoped_routes.append(
                            {
                                "data": {
                                    "entities": [],
                                    "relationships": [],
                                    "chunks": (
                                        bm25_result
                                        if isinstance(bm25_result, list)
                                        else []
                                    ),
                                    "references": [],
                                }
                            }
                        )
                    if graph_task_index is not None:
                        graph_result = scoped_recall_results[graph_task_index]
                        graph_data = (
                            graph_result.get("data", {})
                            if isinstance(graph_result, dict)
                            else {}
                        )
                        graph_chunks = [
                            chunk
                            for chunk in list(graph_data.get("chunks") or [])
                            if _path_matches(str(chunk.get("file_path") or ""))
                        ]
                        scoped_routes.append(
                            {
                                "data": {
                                    # For a file-scoped request only source chunks
                                    # are safe evidence; unscoped graph metadata may
                                    # originate in another material.
                                    "entities": [],
                                    "relationships": [],
                                    "chunks": graph_chunks,
                                    "references": [],
                                }
                            }
                        )

                    if retrieval_mode == "semantic":
                        semantic_route_weights = [1.0, 1.0]
                        if graph_task_index is not None:
                            semantic_route_weights.append(0.35)
                        scoped_data = _merge_expanded_query_data(
                            scoped_routes,
                            top_k=scoped_limit,
                            chunk_top_k=fusion_candidate_limit,
                            route_weights=semantic_route_weights,
                        )
                    elif retrieval_mode == "expanded" or need_graph:
                        scoped_data = _merge_expanded_query_data(
                            scoped_routes,
                            top_k=scoped_limit,
                            chunk_top_k=fusion_candidate_limit,
                        )
                    else:
                        scoped_data = {
                            "entities": [],
                            "relationships": [],
                            "chunks": scoped_query_results[0]
                            if scoped_query_results
                            else [],
                            "references": [],
                        }

                    baseline_scoped_data = sanitize_retrieval_data(
                        {
                            "entities": [],
                            "relationships": [],
                            "chunks": (
                                scoped_query_results[0]
                                if scoped_query_results else []
                            ),
                            "references": [],
                        },
                        excluded_keywords=query_param.excluded_file_path_keywords,
                        excluded_paths=query_param.excluded_file_paths,
                    )
                    baseline_scoped_chunks = baseline_scoped_data["chunks"][
                        :scoped_limit
                    ]
                    result_chunk_limit = (
                        expanded_scoped_limit
                        if retrieval_mode == "expanded"
                        else scoped_limit
                    )
                    scoped_chunks = scoped_data["chunks"]
                    scoped_final_rerank_applied = False
                    if scoped_chunks and query_param.enable_rerank:
                        scoped_chunks_before_rerank = list(scoped_chunks)
                        try:
                            from lightrag.utils import apply_rerank_if_enabled
                            scoped_data["chunks"] = await apply_rerank_if_enabled(
                                question,
                                scoped_chunks,
                                {
                                    "rerank_model_func": (
                                        kng_instance.rag.lightrag.rerank_model_func
                                    )
                                },
                                enable_rerank=True,
                                top_n=result_chunk_limit,
                            )
                            scoped_data["chunks"] = _preserve_baseline_chunks(
                                [],
                                [
                                    *scoped_data["chunks"],
                                    *scoped_chunks_before_rerank,
                                ],
                                result_chunk_limit,
                            )
                            scoped_final_rerank_applied = True
                        except Exception as exc:
                            logger.warning(
                                "Scoped retrieval rerank failed; using vector ranking: %s",
                                exc,
                            )
                    scoped_data = sanitize_retrieval_data(
                        scoped_data,
                        excluded_keywords=query_param.excluded_file_path_keywords,
                        excluded_paths=query_param.excluded_file_paths,
                    )
                    if retrieval_mode == "expanded":
                        if scoped_final_rerank_applied:
                            scoped_data["chunks"] = _preserve_baseline_chunks(
                                [],
                                [
                                    *scoped_data["chunks"],
                                    *baseline_scoped_chunks,
                                ],
                                expanded_scoped_limit,
                            )
                        else:
                            scoped_data["chunks"] = _preserve_baseline_chunks(
                                baseline_scoped_chunks,
                                scoped_data["chunks"],
                                expanded_scoped_limit,
                            )
                        scoped_data = sanitize_retrieval_data(
                            scoped_data,
                            excluded_keywords=query_param.excluded_file_path_keywords,
                            excluded_paths=query_param.excluded_file_paths,
                        )
                    else:
                        scoped_data["chunks"] = scoped_data["chunks"][
                            :scoped_limit
                        ]

                    context_text = "\n\n".join(
                        (
                            f"[材料：{chunk.get('file_path', '')}]\n"
                            f"{chunk.get('content', '')}"
                        )
                        for chunk in scoped_data["chunks"]
                    )
                    mode_label = "扩展" if retrieval_mode == "expanded" else "相关"
                    if context_text:
                        llm_prompt = f"""请仅依据下列从用户所选文件中通过{mode_label}检索命中的材料片段回答。
只回答材料明确写出且与用户原问题直接相关的事实。材料只能回答一部分时，先回答这部分并说明范围有限。不要使用所选文件之外的知识。
当用户问有哪些文件、涉及哪些材料或明确要求清单时，直接按文件列出材料中有依据的相关文件。每份文件只列一次，并简要说明它与问题的关系。若材料覆盖范围有限，在清单后用一句话说明。
不要在正文中生成引用编号、单独的参考资料章节或参考文献。界面会在回答下方单独显示已核实的来源。

{PROMPTS["evidence_found_policy"]}

材料片段：
{context_text}

用户问题：{question}"""
                    else:
                        llm_prompt = f"""在用户所选文件中未检索到与问题相关的材料片段。
请直接说明未找到相关内容，不要使用所选文件之外的知识回答。

用户问题：{question}"""

                    use_llm_func = (
                        query_param.model_func
                        or kng_instance.rag.lightrag.llm_model_func
                    )
                    from functools import partial
                    use_llm_func = partial(use_llm_func, _priority=8)
                    context_data = scoped_data if scoped_data["chunks"] else None
                    if stream:
                        response_iter = await use_llm_func(
                            llm_prompt,
                            system_prompt=system_prompt,
                            history_messages=conversation_history,
                            stream=True,
                        )
                        return StreamingResponse(
                            _sse_event_generator(
                                chatcmpl_id,
                                model,
                                context_data,
                                response_iter,
                            ),
                            media_type="text/event-stream",
                        )

                    final_response = await use_llm_func(
                        llm_prompt,
                        system_prompt=system_prompt,
                        history_messages=conversation_history,
                        stream=False,
                    )
                    if not isinstance(final_response, str):
                        final_response = str(final_response)
                    response_data = {
                        "id": chatcmpl_id,
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": final_response,
                            },
                            "finish_reason": "stop",
                        }],
                    }
                    if context_data:
                        response_data["context"] = context_data
                    return JSONResponse(response_data)

                filtered_chunks = []
                for chunk in all_chunks_raw:
                    if _path_matches(chunk.get("file_path") or ""):
                        chunk_copy = dict(chunk)
                        # 统一字段名，兼容前端和后续处理
                        chunk_id = chunk.get("__id__", "") or chunk.get("id", "")
                        chunk_copy["chunk_id"] = chunk_id
                        chunk_copy["_id"] = chunk_id
                        chunk_copy["id"] = chunk_id
                        
                        # 从 text_chunks KV存储中补充 page_number 字段
                        if not chunk_copy.get("page_number"):
                            try:
                                text_chunks_db = kng_instance.rag.lightrag.text_chunks
                                if text_chunks_db and chunk_id:
                                    chunk_data = await text_chunks_db.get_by_id(chunk_id)
                                    if chunk_data and chunk_data.get("page_number"):
                                        chunk_copy["page_number"] = chunk_data["page_number"]
                            except Exception as e:
                                logger.debug(f"Failed to get page_number from text_chunks for {chunk_id}: {e}")
                        
                        filtered_chunks.append(chunk_copy)

                # 同步拉取这些文件相关的实体和关系（轻量、直接遍历 vdb）
                filtered_entities: list = []
                filtered_relationships: list = []
                try:
                    entities_vdb = kng_instance.rag.lightrag.entities_vdb
                    if entities_vdb:
                        for ent in await entities_vdb.get_all():
                            if _path_matches(ent.get("file_path") or ""):
                                filtered_entities.append(ent)
                except Exception as e:
                    logger.debug(f"entities_vdb read skipped: {e}")

                try:
                    relationships_vdb = kng_instance.rag.lightrag.relationships_vdb
                    if relationships_vdb:
                        for rel in await relationships_vdb.get_all():
                            if _path_matches(rel.get("file_path") or ""):
                                filtered_relationships.append(rel)
                except Exception as e:
                    logger.debug(f"relationships_vdb read skipped: {e}")

                logger.info(
                    f"Direct file_path retrieval: {len(filtered_chunks)} chunks, "
                    f"{len(filtered_entities)} entities, {len(filtered_relationships)} relationships "
                    f"for files {normalized_file_paths}"
                )

                raw_data = {
                    "entities": filtered_entities,
                    "relationships": filtered_relationships,
                    "chunks": filtered_chunks,
                    "references": [],
                }

                if raw_data and (raw_data.get("chunks") or raw_data.get("entities") or raw_data.get("relationships")):
                    filtered_entities = raw_data["entities"]
                    filtered_relationships = raw_data["relationships"]
                    filtered_chunks = raw_data["chunks"]
                    filtered_references = raw_data.get("references", [])

                    logger.info(
                        f"Final filtered data: {len(filtered_entities)} entities, "
                        f"{len(filtered_relationships)} relationships, {len(filtered_chunks)} chunks"
                    )

                    # Build context from filtered data and call LLM
                    context_text = ""
                    if filtered_entities:
                        context_text += "\n--- Entities ---\n"
                        for e in filtered_entities:
                            context_text += f"- {e.get('entity_name', '')} ({e.get('entity_type', '')}): {e.get('description', '')}\n"
                    if filtered_relationships:
                        context_text += "\n--- Relationships ---\n"
                        for r in filtered_relationships:
                            context_text += f"- {r.get('src_id', '')} -> {r.get('tgt_id', '')}: {r.get('description', '')}\n"
                    if filtered_chunks:
                        context_text += "\n--- Document Chunks ---\n"
                        for c in filtered_chunks:
                            context_text += f"\n{c.get('content', '')}\n"

                    # Build LLM prompt with filtered context
                    llm_prompt = question
                    if context_text:
                        llm_prompt = f"""Based on the following document content, please answer the user's question.
If the content doesn't contain enough information to answer, say so honestly.

Context:
{context_text}

User Question: {question}"""

                    # Call LLM directly with the filtered context
                    use_llm_func = query_param.model_func or kng_instance.rag.lightrag.llm_model_func
                    from functools import partial
                    use_llm_func = partial(use_llm_func, _priority=8)

                    if stream:
                        response_iter = await use_llm_func(
                            llm_prompt,
                            system_prompt=system_prompt,
                            history_messages=conversation_history,
                            stream=True,
                        )
                        context_data = None
                        if filtered_entities or filtered_relationships or filtered_chunks:
                            context_data = {
                                "entities": filtered_entities,
                                "relationships": filtered_relationships,
                                "chunks": filtered_chunks,
                                "references": filtered_references,
                            }
                        return StreamingResponse(
                            _sse_event_generator(chatcmpl_id, model, context_data, response_iter),
                            media_type="text/event-stream"
                        )
                    else:
                        final_response = await use_llm_func(
                            llm_prompt,
                            system_prompt=system_prompt,
                            history_messages=conversation_history,
                            stream=False,
                        )
                        if type(final_response) is not str:
                            final_response = str(final_response)
                        response_data = {
                            "id": chatcmpl_id,
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": model,
                            "choices": [{
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": final_response
                                },
                                "finish_reason": "stop"
                            }]
                        }
                        if filtered_entities or filtered_relationships or filtered_chunks:
                            response_data["context"] = {
                                "entities": filtered_entities,
                                "relationships": filtered_relationships,
                                "chunks": filtered_chunks,
                                "references": filtered_references,
                            }
                        return JSONResponse(response_data)
                else:
                    # file_paths 已提供但库里没有这些文件的 chunk（可能未扫描或路径不匹配）
                    # 直接给出友好提示，而不是再去跑一次无效的语义搜索
                    logger.info(f"No chunks/entities/relationships found for files {normalized_file_paths}")
                    file_list_str = "\n".join(f"- {fp}" for fp in file_paths)
                    error_msg = (
                        f"未在知识库中找到所选文件的索引内容。可能的原因：\n"
                        f"1. 这些文件尚未被扫描入库，请先在文件树中触发扫描；\n"
                        f"2. 文件路径与已索引的路径不匹配（请确认文件位于 input_dir 下并已成功处理）。\n\n"
                        f"所选文件：\n{file_list_str}"
                    )
                    if stream:
                        async def _error_stream():
                            chunk_data = {
                                "id": chatcmpl_id,
                                "object": "chat.completion.chunk",
                                "created": int(time.time()),
                                "model": model,
                                "choices": [{
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": error_msg},
                                    "finish_reason": "stop",
                                }],
                            }
                            yield f"data: {json.dumps(chunk_data, ensure_ascii=False)}\n\n"
                            yield "data: [DONE]\n\n"
                        return StreamingResponse(
                            _error_stream(),
                            media_type="text/event-stream",
                        )
                    else:
                        return JSONResponse({
                            "id": chatcmpl_id,
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": model,
                            "choices": [{
                                "index": 0,
                                "message": {"role": "assistant", "content": error_msg},
                                "finish_reason": "stop",
                            }],
                        })
            else:
                if (
                    retrieval_mode == "expanded"
                    or (retrieval_mode == "semantic" and knowledge_source != "web")
                    or need_graph
                ):
                    lightrag_instance = kng_instance.rag.lightrag
                    use_llm_func = (
                        query_param.model_func or lightrag_instance.llm_model_func
                    )
                    from functools import partial
                    use_llm_func = partial(use_llm_func, _priority=8)

                    expanded_queries = [retrieval_query] if retrieval_query else []
                    if retrieval_mode == "expanded":
                        expansion_prompt = f"""请为下面的问题生成用于知识库检索的扩展查询。
要求：
1. 只扩展同义表达、全称、缩写和同一事项的规范表述，不要扩展到邻近概念，不要回答问题；
2. 每个查询都必须保留原问题的核心主体、核心事项、人名、机构名、数字、年份和限定条件；
3. 生成 2 到 4 个简洁、互补但含义等价的查询表达；
4. 只输出 JSON，格式为 {{"queries": ["查询1", "查询2"]}}。

原始问题：{retrieval_query}"""
                        try:
                            expansion_response = await use_llm_func(
                                expansion_prompt,
                                system_prompt=(
                                    "你是检索查询扩展器，只输出符合要求的 JSON。"
                                ),
                                history_messages=[],
                                stream=False,
                            )
                            expanded_queries = _parse_expanded_queries(
                                expansion_response, retrieval_query, max_queries=5
                            )
                        except Exception as exc:
                            logger.warning(
                                "Expanded retrieval query generation failed; "
                                "falling back to the rewritten query: %s",
                                exc,
                            )

                    try:
                        effective_top_k = max(1, int(query_param.top_k))
                    except (TypeError, ValueError):
                        effective_top_k = 20
                    try:
                        effective_chunk_top_k = max(
                            1, int(query_param.chunk_top_k or effective_top_k)
                        )
                    except (TypeError, ValueError):
                        effective_chunk_top_k = effective_top_k
                    final_chunk_limit = (
                        min(effective_chunk_top_k * 2, 100)
                        if retrieval_mode == "expanded"
                        else effective_chunk_top_k
                    )
                    route_candidate_limit = min(
                        effective_chunk_top_k * 4, 100
                    )
                    fusion_candidate_limit = (
                        min(route_candidate_limit * 2, 100)
                        if retrieval_mode == "expanded"
                        else route_candidate_limit
                    )

                    if retrieval_mode == "expanded":
                        logger.info(
                            "Expanded retrieval generated %d queries: %s",
                            len(expanded_queries),
                            expanded_queries,
                        )
                    web_search_task = None
                    if knowledge_source in {"web", "both"}:
                        web_search_task = asyncio.gather(
                            *[
                                asyncio.to_thread(
                                    web_search_with_references,
                                    expanded_query,
                                )
                                for expanded_query in expanded_queries
                            ],
                            return_exceptions=True,
                        )

                    if knowledge_source == "web":
                        # Pure web mode must not touch local graph/vector stores.
                        query_results = []
                    else:
                        local_query_param = replace(
                            query_param,
                            knowledge_source="kg",
                            enable_rerank=False,
                            chunk_top_k=route_candidate_limit,
                        )
                        recall_tasks = [
                            lightrag_instance.aquery_data(
                                expanded_query, param=local_query_param
                            )
                            for expanded_query in expanded_queries
                        ]
                        if retrieval_mode in {"semantic", "expanded"}:
                            recall_tasks.append(
                                _retrieve_bm25_route(
                                    lightrag_instance,
                                    (
                                        retrieval_query
                                        if retrieval_mode == "semantic"
                                        else question
                                    ),
                                    candidate_limit=route_candidate_limit,
                                )
                            )
                        if need_graph:
                            recall_tasks.append(
                                _retrieve_graph_route(
                                    lightrag_instance,
                                    retrieval_query,
                                    query_param,
                                    candidate_limit=route_candidate_limit,
                                )
                            )
                        query_results = await asyncio.gather(
                            *recall_tasks,
                            return_exceptions=True,
                        )
                    original_data = (
                            query_results[0].get("data", {})
                            if query_results
                            and isinstance(query_results[0], dict)
                            else {}
                        )
                    baseline_data = sanitize_retrieval_data(
                            {
                                "entities": [],
                                "relationships": [],
                                "chunks": list(original_data.get("chunks") or []),
                                "references": [],
                            },
                            excluded_keywords=query_param.excluded_file_path_keywords,
                            excluded_paths=query_param.excluded_file_paths,
                        )
                    baseline_chunks = baseline_data["chunks"][
                            :effective_chunk_top_k
                        ]

                    semantic_route_weights = None
                    if retrieval_mode == "semantic" and knowledge_source != "web":
                        semantic_route_weights = [1.0, 1.0]
                        if need_graph:
                            semantic_route_weights.append(0.35)
                    merged_data = _merge_expanded_query_data(
                        query_results,
                        top_k=effective_top_k,
                        chunk_top_k=fusion_candidate_limit,
                        route_weights=semantic_route_weights,
                    )

                    merged_data = sanitize_retrieval_data(
                            merged_data,
                            excluded_keywords=query_param.excluded_file_path_keywords,
                            excluded_paths=query_param.excluded_file_paths,
                        )

                    final_rerank_applied = False
                    if merged_data["chunks"] and query_param.enable_rerank:
                            fused_chunks_before_rerank = list(merged_data["chunks"])
                            try:
                                from lightrag.utils import apply_rerank_if_enabled
                                merged_data["chunks"] = await apply_rerank_if_enabled(
                                    question,
                                    merged_data["chunks"],
                                    {
                                        "rerank_model_func": (
                                            lightrag_instance.rerank_model_func
                                        )
                                    },
                                    enable_rerank=True,
                                    top_n=final_chunk_limit,
                                )
                                merged_data["chunks"] = _preserve_baseline_chunks(
                                    [],
                                    [
                                        *merged_data["chunks"],
                                        *fused_chunks_before_rerank,
                                    ],
                                    fusion_candidate_limit,
                                )
                                final_rerank_applied = True
                            except Exception as exc:
                                logger.warning(
                                    "Expanded retrieval final rerank failed; "
                                    "using fused ranking: %s",
                                    exc,
                                )
                    merged_data = sanitize_retrieval_data(
                            merged_data,
                            excluded_keywords=query_param.excluded_file_path_keywords,
                            excluded_paths=query_param.excluded_file_paths,
                        )
                    if knowledge_source != "web" or web_search_task is not None:
                        if final_rerank_applied:
                            # A successful final rerank owns the result order.
                            # Keep original-query recall coverage by appending
                            # any missing baseline chunks instead of prepending
                            # them and silently undoing the reranker.
                            merged_data["chunks"] = _preserve_baseline_chunks(
                                [],
                                [*merged_data["chunks"], *baseline_chunks],
                                final_chunk_limit,
                            )
                        elif retrieval_mode == "expanded":
                            # Without a usable final rerank, retain the stable
                            # baseline-first fallback ordering.
                            merged_data["chunks"] = _preserve_baseline_chunks(
                                baseline_chunks,
                                merged_data["chunks"],
                                final_chunk_limit,
                            )
                        else:
                            # Related retrieval uses the fused BM25/vector order.
                            # Prepending the vector baseline here would silently
                            # discard keyword-only hits when the result limit is full.
                            merged_data["chunks"] = merged_data["chunks"][
                                :final_chunk_limit
                            ]
                        merged_data = sanitize_retrieval_data(
                            merged_data,
                            excluded_keywords=query_param.excluded_file_path_keywords,
                            excluded_paths=query_param.excluded_file_paths,
                        )
                        merged_data, school_scopes = (
                            filter_retrieval_data_by_school_scope(
                                merged_data,
                                question,
                            )
                        )
                        if school_scopes:
                            logger.info(
                                "Retrieval constrained to school scope(s): %s",
                                school_scopes,
                            )

                        web_context_parts: list[str] = []
                        if web_search_task is not None:
                            web_search_batches = await web_search_task
                            seen_web_sources: set[str] = set()
                            next_reference_id = (
                                len(merged_data.get("references", [])) + 1
                            )
                            for batch in web_search_batches:
                                if isinstance(batch, BaseException):
                                    logger.warning(
                                        "Expanded web search failed: %s", batch
                                    )
                                    continue
                                _, batch_references = batch
                                for reference in batch_references:
                                    source_key = str(
                                        reference.get("url")
                                        or reference.get("title")
                                        or reference.get("snippet")
                                        or ""
                                    ).strip()
                                    if not source_key or source_key in seen_web_sources:
                                        continue
                                    seen_web_sources.add(source_key)
                                    normalized_reference = dict(reference)
                                    normalized_reference["reference_id"] = str(
                                        next_reference_id
                                    )
                                    next_reference_id += 1
                                    merged_data.setdefault(
                                        "references", []
                                    ).append(normalized_reference)
                                    web_context_parts.append(
                                        f"[Network Source "
                                        f"{normalized_reference['reference_id']}]\n"
                                        f"Title: "
                                        f"{normalized_reference.get('title', '')}\n"
                                        f"URL: "
                                        f"{normalized_reference.get('url', '')}\n"
                                        f"Content: "
                                        f"{normalized_reference.get('snippet', '')}"
                                    )

                        # A usable answer must have source chunks. Entity-only
                        # context cannot produce a navigable citation and was the
                        # cause of apparently successful but unreferenced answers.
                        has_expanded_context = bool(
                            merged_data.get("chunks") or web_context_parts
                        )
                        if not has_expanded_context:
                            logger.info(
                                "Expanded retrieval returned no merged context"
                            )
                            no_evidence_text = (
                                "知识库中没有检索到与该问题相关的材料。"
                            )
                            async def _no_evidence_iterator():
                                yield no_evidence_text
                            result = {
                                "status": "success",
                                "data": {
                                    "entities": [],
                                    "relationships": [],
                                    "chunks": [],
                                    "references": [],
                                },
                                "llm_response": {
                                    "content": no_evidence_text,
                                    "response_iterator": (
                                        _no_evidence_iterator() if stream else None
                                    ),
                                    "is_streaming": stream,
                                },
                            }
                        else:
                            context_parts: list[str] = []
                            if merged_data["entities"]:
                                context_parts.append("--- 实体 ---")
                                context_parts.extend(
                                    (
                                        f"- {item.get('entity_name', '')}"
                                        f"（{item.get('entity_type', '')}）："
                                        f"{item.get('description', '')}"
                                    )
                                    for item in merged_data["entities"]
                                )
                            if merged_data["relationships"]:
                                context_parts.append("--- 关系 ---")
                                context_parts.extend(
                                    (
                                        f"- {item.get('src_id', '')} → "
                                        f"{item.get('tgt_id', '')}："
                                        f"{item.get('description', '')}"
                                    )
                                    for item in merged_data["relationships"]
                                )
                            if merged_data["chunks"]:
                                context_parts.append("--- 材料片段 ---")
                                context_parts.extend(
                                    (
                                        f"[材料：{item.get('file_path', '')}]\n"
                                        f"{item.get('content', '')}"
                                    )
                                    for item in merged_data["chunks"]
                                )

                            if web_context_parts:
                                context_parts.append("--- 网络搜索结果 ---")
                                context_parts.extend(web_context_parts)

                            extra_instruction = (
                                f"\n附加要求：{query_param.user_prompt}"
                                if query_param.user_prompt
                                else ""
                            )
                            route_instruction = (
                                "扩展查询和图谱关系只用于查找材料，不代表用户提出了新的问题。"
                                if retrieval_mode == "expanded"
                                else "图谱关系只用于补充查找原始材料，不得脱离材料作答。"
                            )
                            answer_prompt = f"""请仅依据下列检索材料回答用户的原始问题。
{route_instruction}
只回答材料明确写出且与原始问题直接相关的事实。材料只能回答一部分时，先回答这部分并说明范围有限。
不要把同一机构的一般规划、治理、招聘、福利等邻近内容拼凑成原问题的答案，不要编造。
当用户问有哪些文件、涉及哪些材料或明确要求清单时，直接按文件列出材料中有依据的相关文件。每份文件只列一次，并简要说明它与问题的关系。若材料覆盖范围有限，在清单后用一句话说明。
不要在正文中生成引用编号、单独的参考资料章节或参考文献。界面会在回答下方单独显示已核实的来源。
回答格式：{query_param.response_type}。{extra_instruction}

{PROMPTS["evidence_found_policy"]}

检索材料：
{chr(10).join(context_parts)}

用户原始问题：{question}"""

                            context_data = merged_data
                            if stream:
                                response_iter = await use_llm_func(
                                    answer_prompt,
                                    system_prompt=system_prompt,
                                    history_messages=conversation_history,
                                    stream=True,
                                )
                                return StreamingResponse(
                                    _sse_event_generator(
                                        chatcmpl_id,
                                        model,
                                        context_data,
                                        response_iter,
                                    ),
                                    media_type="text/event-stream",
                                )

                            final_response = await use_llm_func(
                                answer_prompt,
                                system_prompt=system_prompt,
                                history_messages=conversation_history,
                                stream=False,
                            )
                            if not isinstance(final_response, str):
                                final_response = str(final_response)
                            return JSONResponse(
                                {
                                    "id": chatcmpl_id,
                                    "object": "chat.completion",
                                    "created": int(time.time()),
                                    "model": model,
                                    "choices": [
                                        {
                                            "index": 0,
                                            "message": {
                                                "role": "assistant",
                                                "content": final_response,
                                            },
                                            "finish_reason": "stop",
                                        }
                                    ],
                                    "context": context_data,
                                }
                            )
                else:
                    result = await kng_instance.rag.lightrag.aquery_llm(
                        retrieval_query,
                        param=query_param,
                        system_prompt=system_prompt,
                    )

            # Extract context data from raw_data
            raw_data = result.get("data", {})
            if raw_data:
                if knowledge_source == "web":
                    raw_data = _web_only_retrieval_data(raw_data)
                else:
                    raw_data = sanitize_retrieval_data(
                        raw_data,
                        excluded_keywords=query_param.excluded_file_path_keywords,
                        excluded_paths=query_param.excluded_file_paths,
                    )
                    raw_data, school_scopes = filter_retrieval_data_by_school_scope(
                        raw_data,
                        question,
                    )
                    if school_scopes:
                        logger.info(
                            "LightRAG result constrained to school scope(s): %s",
                            school_scopes,
                        )
            context_data = None
            if raw_data:
                context_entities = raw_data.get("entities", [])
                context_relationships = raw_data.get("relationships", [])
                context_chunks = raw_data.get("chunks", [])
                context_references = raw_data.get("references", [])
                if context_entities or context_relationships or context_chunks or context_references:
                    context_data = {
                        "entities": context_entities,
                        "relationships": context_relationships,
                        "chunks": context_chunks,
                        "references": context_references,
                    }

            llm_response = result.get("llm_response", {})

            if not stream:
                final_response = llm_response.get("content", "")
                response_data = {
                    "id": chatcmpl_id,
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": final_response
                        },
                        "finish_reason": "stop"
                    }]
                }
                if context_data:
                    response_data["context"] = context_data
                return JSONResponse(response_data)

            # Streaming mode
            response_iterator = llm_response.get("response_iterator")

            return StreamingResponse(
                _sse_event_generator(chatcmpl_id, model, context_data, response_iterator),
                media_type="text/event-stream"
            )
        except Exception as e:
            logger.error(f"Error in openai_chat_completions: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=str(e))

    # --- Shared SSE event generator ---

    async def _sse_event_generator(chatcmpl_id, model, context_data, response_iterator, cleanup_fn=None):
        """Shared SSE generator for OpenAI chat completion chunk format.

        Args:
            chatcmpl_id: Unique ID for this completion.
            model: Model name for the response.
            context_data: Optional context dict (entities/relationships/chunks/references).
            response_iterator: Async iterator yielding text chunks.
            cleanup_fn: Optional async callable for cleanup after streaming ends.
        """
        try:
            import json as json_module
            # Emit context as the first SSE event
            if context_data:
                context_event = {"context": context_data}
                yield f"data: {json_module.dumps(context_event)}\n\n"

            final_response = ""
            if response_iterator:
                async for chunk in response_iterator:
                    if chunk:
                        data = {
                            "id": chatcmpl_id,
                            "object": "chat.completion.chunk",
                            "created": int(time.time()),
                            "model": model,
                            "choices": [{
                                "index": 0,
                                "delta": {
                                    "content": chunk
                                },
                                "finish_reason": None
                            }]
                        }
                        if final_response == "":
                            data["choices"][0]["delta"]["role"] = "assistant"
                        yield f"data: {json_module.dumps(data)}\n\n"
                        final_response += chunk

            data = {
                "id": chatcmpl_id,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": final_response
                    },
                    "delta": {},
                    "finish_reason": "stop"
                }]
            }
            yield f"data: {json_module.dumps(data)}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:
            logger.error(f"Error in event generator: {str(e)}")
            logger.error(traceback.format_exc())
            yield f"data: [ERROR] {str(e)}\n\n"
        finally:
            if cleanup_fn:
                try:
                    await cleanup_fn()
                except Exception as e:
                    logger.error(f"Error in cleanup: {e}")

    # --- /completions endpoint (subprocess-based temporary KB from files) ---

    async def _queue_sse_generator(chatcmpl_id, model, queue, cleanup_fn=None):
        """SSE generator that reads from an asyncio.Queue fed by subprocess callbacks."""
        import json as json_module
        try:
            first_chunk = True
            while True:
                item = await queue.get()
                callback_type = item.get("type")
                data = item.get("data", {})

                if callback_type == "context":
                    yield f'data: {json_module.dumps({"context": data})}\n\n'

                elif callback_type == "progress":
                    yield f'data: {json_module.dumps({"progress": data})}\n\n'

                elif callback_type == "chunk":
                    chunk_data = {
                        "id": chatcmpl_id,
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{
                            "index": 0,
                            "delta": {"content": data.get("content", "")},
                            "finish_reason": None,
                        }]
                    }
                    if first_chunk:
                        chunk_data["choices"][0]["delta"]["role"] = "assistant"
                        first_chunk = False
                    yield f'data: {json_module.dumps(chunk_data)}\n\n'

                elif callback_type == "complete":
                    final_data = {
                        "id": chatcmpl_id,
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{
                            "index": 0,
                            "message": {"role": "assistant", "content": data.get("content", "")},
                            "delta": {},
                            "finish_reason": "stop",
                        }]
                    }
                    yield f'data: {json_module.dumps(final_data)}\n\n'
                    yield "data: [DONE]\n\n"
                    break

                elif callback_type == "error":
                    yield f'data: [ERROR] {data.get("message", "Unknown error")}\n\n'
                    break

        except Exception as e:
            logger.error(f"Error in queue SSE generator: {e}")
            yield f'data: [ERROR] {str(e)}\n\n'
        finally:
            if cleanup_fn:
                try:
                    await cleanup_fn()
                except Exception as e:
                    logger.error(f"Error in cleanup: {e}")

    @api.post("/completions/callback/{session_id}")
    async def completion_callback(session_id: str, request: Request):
        """Callback endpoint for completion subprocess to stream results."""
        async with _completion_session_lock:
            queue = _completion_sessions.get(session_id)

        if queue is None:
            raise HTTPException(status_code=404, detail="Session not found")

        data = await request.json()
        await queue.put(data)
        return JSONResponse({"status": "ok"})

    @api.route("/v1/chats_openai/{chat_id}/completions", methods=["POST"])
    async def openai_completions(request: Request):
        """Completions endpoint that spawns a subprocess to answer questions
        based on specified files.

        Supports two request formats:
        1. application/json with "file_paths" referencing files in KnG's input_dir
           — uses the real input_dir and data_dir (no temp files, no cleanup needed)
        2. multipart/form-data with uploaded files (and optional "data" JSON field)
           — uses isolated temp dirs, cleaned up after the subprocess finishes
        Both can be combined in a multipart request.
        """
        import tempfile
        import shutil

        temp_root = None  # Only set when uploaded files exist
        session_id = None
        process = None

        try:
            # --- 1. Parse request ---
            messages = []
            file_paths = []
            uploaded_files = []
            stream = False
            model = "kng"
            json_data = {}

            content_type = request.headers.get("content-type", "")

            if "multipart/form-data" in content_type:
                form = await request.form()
                data_field = form.get("data")
                if data_field:
                    json_data = json.loads(str(data_field))
                    messages = json_data.get("messages", [])
                    stream = json_data.get("stream", False)
                    model = json_data.get("model", "kng")
                    file_paths = json_data.get("file_paths", [])
                for key, value in form.multi_items():
                    if key == "files" or (key != "data" and hasattr(value, 'filename') and value.filename):
                        uploaded_files.append(value)
            else:
                json_data = await request.json()
                messages = json_data.get("messages", [])
                stream = json_data.get("stream", False)
                model = json_data.get("model", "kng")
                file_paths = json_data.get("file_paths", [])

            include_self_assessment_reports = json_data.get("include_self_assessment_reports", True)
            completion_retrieval_mode = str(
                json_data.get("retrieval_mode", "semantic")
            ).lower()
            if completion_retrieval_mode not in {"semantic", "exact", "expanded"}:
                completion_retrieval_mode = "semantic"
            if not include_self_assessment_reports:
                file_paths = [
                    file_path
                    for file_path in file_paths
                    if not _is_in_directory_matching(file_path, "自评报告")
                ]
            ignored_xlsx_paths = {
                path.replace("\\", "/").lstrip("/")
                for path in kng_instance.get_ignored_xlsx_file_paths()
            }
            file_paths = [
                file_path
                for file_path in file_paths
                if file_path.replace("\\", "/").lstrip("/") not in ignored_xlsx_paths
            ]

            # Extract question and system prompt from messages
            system_prompt = None
            for msg in messages:
                if msg.get("role") == "system":
                    system_prompt = msg.get("content", "")
                    break
            non_system_messages = [msg for msg in messages if msg.get("role") != "system"]
            question = non_system_messages[-1]["content"] if non_system_messages else ""

            # Extract QueryParam fields
            _qp_data = json_data if 'json_data' in dir() else {}
            completion_top_k = _qp_data.get("top_k")
            completion_response_type = _qp_data.get("response_type")
            completion_user_prompt = _qp_data.get("user_prompt")

            if not question:
                raise HTTPException(status_code=400, detail="No question provided in messages.")

            if not file_paths and not uploaded_files:
                raise HTTPException(status_code=400, detail="No files provided. Use file_paths or upload files.")

            # --- 2. Determine input_dir and data_dir ---
            # When only file_paths (no uploads): use real input_dir + data_dir directly
            # When uploads exist: create isolated temp dirs
            has_uploads = bool(uploaded_files)

            # For file_paths mode without uploads, the subprocess shares the real data_dir
            # with the scan process. Block if a scan is running to avoid concurrent writes.
            if not has_uploads and scan_manager.is_scanning:
                raise HTTPException(
                    status_code=409,
                    detail="A scan is currently in progress. Please wait for it to finish before querying referenced files.",
                )

            # Track whether this completion will trigger scan progress in SystemStatus
            completion_triggers_scan = not has_uploads and bool(file_paths)
            scan_session_id = None

            if has_uploads:
                temp_root = tempfile.mkdtemp(prefix="kng_completion_")
                temp_input_dir = os.path.join(temp_root, "input")
                temp_data_dir = os.path.join(temp_root, "data")
                os.makedirs(temp_input_dir, exist_ok=True)
                os.makedirs(temp_data_dir, exist_ok=True)

                # Save uploaded files to temp input dir
                for upload in uploaded_files:
                    if not hasattr(upload, 'read') or not hasattr(upload, 'filename'):
                        continue
                    filename = upload.filename or "uploaded_file"
                    file_path = Path(temp_input_dir) / filename
                    raw = await upload.read()
                    file_path.write_bytes(raw)
                    logger.info(f"Saved uploaded file: {filename} ({len(raw)} bytes)")

                # Copy file_paths references into temp_input_dir too
                if file_paths:
                    src_input = Path(kng_instance.input_dir)
                    for fp in file_paths:
                        src = src_input / fp.lstrip('/')
                        if src.exists():
                            dst = Path(temp_input_dir) / fp.lstrip('/')
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(str(src), str(dst))
                            logger.info(f"Copied file_path to temp: {fp}")

                completion_input_dir = temp_input_dir
                completion_data_dir = temp_data_dir
            else:
                # Pure file_paths mode: use real dirs, no temp files
                completion_input_dir = kng_instance.input_dir
                completion_data_dir = kng_instance.data_dir

            # --- 3. Create session + queue ---
            session_id = f"completion_{int(time.time() * 1000)}_{os.urandom(4).hex()}"
            queue = asyncio.Queue()
            async with _completion_session_lock:
                _completion_sessions[session_id] = queue

            chatcmpl_id = f"chatcmpl-{uuid.uuid4().hex.replace('-', '')}"

            # --- 4. Build subprocess command ---
            internal_callback_base_url = _get_internal_callback_base_url()
            callback_url = (
                f"{internal_callback_base_url}/api/completions/callback"
            )

            cmd = [
                sys.executable,
                KNG_SCAN_SCRIPT,
                completion_input_dir,
                "--data-dir", completion_data_dir,
                "--completion-mode",
                "--completion-question", question,
                "--completion-callback-url", callback_url,
                "--completion-session-id", session_id,
            ]
            if system_prompt:
                cmd.extend(["--completion-system-prompt", system_prompt])
            if stream:
                cmd.append("--completion-stream")
            # Pass file_paths so subprocess can filter which files to scan
            if file_paths:
                cmd.append("--completion-file-paths")
                cmd.extend(file_paths)
            # Pass parser configuration from last scan config
            scan_parser = kng_instance._last_scan_config.get("parser") or kng_instance.parser
            scan_mineru = kng_instance._last_scan_config.get("mineru_api_url") or kng_instance.mineru_api_url
            scan_docling = kng_instance._last_scan_config.get("docling_api_url") or kng_instance.docling_api_url
            if scan_parser:
                cmd.extend(["--parser", scan_parser])
            if scan_mineru:
                cmd.extend(["--mineru-api-url", scan_mineru])
            if scan_docling:
                cmd.extend(["--docling-api-url", scan_docling])
            # Pass multimodal and scan config flags from last scan config
            scan_enable_image = kng_instance._last_scan_config.get("enable_image", True)
            scan_enable_table = kng_instance._last_scan_config.get("enable_table", True)
            scan_enable_equation = kng_instance._last_scan_config.get("enable_equation", True)
            if not scan_enable_image:
                cmd.append("--completion-no-image")
            if not scan_enable_table:
                cmd.append("--completion-no-table")
            if not scan_enable_equation:
                cmd.append("--completion-no-equation")
            # Pass QueryParam fields to subprocess
            if completion_top_k is not None:
                cmd.extend(["--completion-top-k", str(completion_top_k)])
            if completion_response_type:
                cmd.extend(["--completion-response-type", completion_response_type])
            if completion_user_prompt:
                cmd.extend(["--completion-user-prompt", completion_user_prompt])
            cmd.extend([
                "--completion-retrieval-mode",
                completion_retrieval_mode,
            ])

            # --- 4b. Scan progress for file_paths mode ---
            # When referencing files from input_dir, the subprocess may scan unprocessed files.
            # Register a scan session so progress callbacks update scan_manager → SystemStatus.
            if completion_triggers_scan:
                scan_session_id = f"scan_{int(time.time() * 1000)}_{os.urandom(4).hex()}"
                async with _session_lock:
                    _scan_sessions.add(scan_session_id)
                # Set scan_manager state so /status reflects active scanning
                scan_manager.is_scanning = True
                scan_manager._scan_completed = False
                scan_manager.scan_start_time = time.time()
                scan_manager.scan_error = None
                scan_manager.session_id = scan_session_id
                kng_instance.scanning = True
                kng_instance.last_scan_error = None
                # Build scan callback URL (same endpoint as regular scan callbacks)
                scan_callback_url = (
                    f"{internal_callback_base_url}/api/scan/progress/callback"
                )
                cmd.extend([
                    "--completion-scan-callback-url", scan_callback_url,
                    "--completion-scan-session-id", scan_session_id,
                ])
                logger.info(f"Completion scan session registered: {scan_session_id}")

            logger.info(f"Starting completion subprocess: {' '.join(cmd)}")

            # --- 5. Spawn subprocess ---
            popen_kwargs = dict(
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=scan_manager._get_env_config(),
                cwd=current_dir,
            )
            if sys.platform == 'win32':
                popen_kwargs['creationflags'] = 0x00000200
            else:
                popen_kwargs['start_new_session'] = True

            loop = asyncio.get_event_loop()
            process = await loop.run_in_executor(
                None,
                lambda: subprocess.Popen(cmd, **popen_kwargs)
            )
            logger.info(f"Completion subprocess started with PID {process.pid}")

            # --- 6. Cleanup function ---
            _session_id = session_id
            _temp_root = temp_root
            _process = process
            _scan_session_id = scan_session_id
            async def cleanup():
                # Remove completion session
                async with _completion_session_lock:
                    _completion_sessions.pop(_session_id, None)
                # Clean up entire temp root (input/ + data/ + any subprocess artifacts)
                if _temp_root:
                    shutil.rmtree(_temp_root, ignore_errors=True)
                # Reset scan_manager state if this completion was tracking scan progress.
                # The scan callback's _on_scan_complete may have already reset some state,
                # but we ensure full cleanup + reinitialization here since the subprocess
                # is done (SSE stream ended means LLM query finished).
                if _scan_session_id:
                    async with _session_lock:
                        _scan_sessions.discard(_scan_session_id)
                    # Only reset if scan callback hasn't already done so
                    if scan_manager.is_scanning:
                        scan_manager.is_scanning = False
                        kng_instance.scanning = False
                        kng_instance.last_scan_end_time = time.time()
                    scan_manager._scan_completed = False
                    scan_manager.scan_error = None
                    scan_manager.session_id = None
                    # Reinitialize to load data that the completion subprocess wrote
                    await scan_manager._reinitialize_kng_instance()
                    logger.info(f"Completion scan session cleaned up: {_scan_session_id}")
                # Kill subprocess if still running
                if _process and _process.poll() is None:
                    try:
                        _process.stdin.close()
                    except Exception:
                        pass
                    try:
                        _process.terminate()
                    except Exception:
                        pass

            # Background task to read subprocess output + detect exit
            _proc = process

            async def _read_completion_output():
                MAX_LOG = 8192
                try:
                    while True:
                        loop = asyncio.get_event_loop()
                        line = await loop.run_in_executor(
                            None,
                            lambda: _proc.stdout.readline()
                        )
                        if not line:
                            break
                        line_str = line.decode('utf-8', errors='replace')[:MAX_LOG].rstrip()
                        if line_str:
                            logger.info(f"[Completion PID {_proc.pid}] {line_str}")
                except Exception as e:
                    logger.error(f"Error reading completion output: {e}")
                finally:
                    _proc.wait()
                    logger.info(f"Completion subprocess (PID {_proc.pid}) exited with code {_proc.returncode}")

            asyncio.create_task(_read_completion_output())

            # --- 7. Return response ---
            if stream:
                return StreamingResponse(
                    _queue_sse_generator(chatcmpl_id, model, queue, cleanup_fn=cleanup),
                    media_type="text/event-stream",
                )
            else:
                # Non-streaming: accumulate from queue
                context_data = None
                full_content = ""
                try:
                    while True:
                        item = await queue.get()
                        callback_type = item.get("type")
                        data = item.get("data", {})

                        if callback_type == "context":
                            context_data = data
                        elif callback_type == "chunk":
                            full_content += data.get("content", "")
                        elif callback_type == "complete":
                            full_content = data.get("content", full_content)
                            break
                        elif callback_type == "error":
                            raise HTTPException(status_code=500, detail=data.get("message", "Completion failed"))
                finally:
                    await cleanup()

                response_data = {
                    "id": chatcmpl_id,
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": full_content},
                        "finish_reason": "stop",
                    }],
                }
                if context_data:
                    response_data["context"] = context_data
                return JSONResponse(response_data)

        except HTTPException:
            if session_id:
                async with _completion_session_lock:
                    _completion_sessions.pop(session_id, None)
            # Clean up scan session if registered
            if scan_session_id:
                async with _session_lock:
                    _scan_sessions.discard(scan_session_id)
                scan_manager.is_scanning = False
                scan_manager._scan_completed = False
                scan_manager.session_id = None
                kng_instance.scanning = False
            if temp_root:
                shutil.rmtree(temp_root, ignore_errors=True)
            if process and process.poll() is None:
                try:
                    process.stdin.close()
                except Exception:
                    pass
                try:
                    process.terminate()
                except Exception:
                    pass
            raise
        except Exception as e:
            if session_id:
                async with _completion_session_lock:
                    _completion_sessions.pop(session_id, None)
            # Clean up scan session if registered
            if scan_session_id:
                async with _session_lock:
                    _scan_sessions.discard(scan_session_id)
                scan_manager.is_scanning = False
                scan_manager._scan_completed = False
                scan_manager.session_id = None
                kng_instance.scanning = False
            if temp_root:
                shutil.rmtree(temp_root, ignore_errors=True)
            if process and process.poll() is None:
                try:
                    process.stdin.close()
                except Exception:
                    pass
                try:
                    process.terminate()
                except Exception:
                    pass
            logger.error(f"Error in openai_completions: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=str(e))

    @api.get("/entity-chunks/{entity_id}")
    async def get_entity_chunks(entity_id: str):
        """Get source chunks for an entity by its ID."""
        try:
            entity_chunks_storage = kng_instance.rag.lightrag.entity_chunks
            record = await entity_chunks_storage.get_by_id(entity_id)
            if not record:
                return JSONResponse({"chunks": []})
            chunk_ids = record.get("chunk_ids", [])
            text_chunks_storage = kng_instance.rag.lightrag.text_chunks
            chunks = []
            for cid in chunk_ids:
                chunk = await text_chunks_storage.get_by_id(cid)
                if chunk:
                    chunks.append({
                        "id": cid,
                        "content": chunk.get("content", ""),
                        "file_path": chunk.get("file_path", ""),
                        "enabled": chunk.get("enabled", True),
                    })
            return JSONResponse({"chunks": chunks})
        except Exception as e:
            logger.error(f"Error getting entity chunks: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @api.get("/graphs/{file_path:path}")
    async def get_graphs(request: Request, file_path: str):
        """
        Get knowledge graph data from GraphML file filtered by file path.
        Path parameter:
        - file_path: The path to the file to filter the graph by (can include subdirectories)
        Query parameters:
        - label: Filter by entity type (optional)
        - max_depth: Maximum depth for graph traversal (optional, default: 3)
        - max_nodes: Maximum number of nodes to return (optional, default: 1000)
        """
        try:
            logger.info(f"=== /api/graphs/{file_path} endpoint called ===")

            # Get query parameters
            label = request.query_params.get("label", "*")
            max_depth = int(request.query_params.get("max_depth", 3))
            max_nodes = int(request.query_params.get("max_nodes", 1000))

            logger.info(f"Query params: label={label}, max_depth={max_depth}, max_nodes={max_nodes}, file_path={file_path}")

            # Use the full file path for filtering (kng handles subdirectories internally)
            # The file_path can be just filename (e.g., "test.docx") or include subdirectories (e.g., "subdir/test.docx")
            file_path_filter = file_path.lstrip('/')
            logger.info(f"Using file path filter: {file_path_filter}")

            # Use the get_knowledge_graph method from the graph storage with file_path_filter
            knowledge_graph = await kng_instance.rag.lightrag.chunk_entity_relation_graph.get_knowledge_graph(
                node_label=label,
                max_depth=max_depth,
                max_nodes=max_nodes,
                file_path_filter=file_path_filter
            )

            # Convert KnowledgeGraph object to the expected format
            nodes = []
            edges = []

            # Process nodes
            for node in knowledge_graph.nodes:
                nodes.append({
                    "id": node.id,
                    "labels": node.labels,
                    "properties": node.properties
                })

            # Process edges
            for edge in knowledge_graph.edges:
                edges.append({
                    "id": edge.id,
                    "source": edge.source,
                    "target": edge.target,
                    "type": edge.type,
                    "properties": edge.properties
                })

            return {
                "nodes": nodes,
                "edges": edges,
                "is_truncated": knowledge_graph.is_truncated,
                "filtered_by_file": file_path  # Indicate if results were filtered by file
            }

        except Exception as e:
            logger.error(f"Error reading graph data: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error reading graph data: {str(e)}")


    # ========== Entity CRUD Operations ==========

    @api.post("/entities")
    async def create_entity(request: Request):
        """
        Create a new entity in the knowledge graph.

        Request body:
        {
            "entity_name": "Entity Name",
            "entity_type": "concept",  // optional
            "description": "Description"  // optional
        }
        """
        try:
            data = await request.json()
            entity_name = data.get("entity_name")
            if not entity_name:
                raise HTTPException(status_code=400, detail="entity_name is required")

            entity_type = data.get("entity_type", "concept")
            description = data.get("description", "")
            file_path = data.get("file_path", "").lstrip("/")

            logger.info(f"Creating entity: {entity_name}, type: {entity_type}, file_path: {file_path!r}")

            # Build entity data
            entity_data = {
                "entity_type": entity_type,
                "description": description
            }
            if file_path:
                entity_data["file_path"] = file_path

            # Call LightRAG's create_entity method
            result = await kng_instance.rag.lightrag.acreate_entity(
                entity_name,
                entity_data
            )

            return JSONResponse({
                "message": "Entity created successfully",
                "entity": result
            }, status_code=201)

        except Exception as e:
            logger.error(f"Error creating entity: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error creating entity: {str(e)}")


    @api.put("/entities/{entity_name:path}")
    async def edit_entity(request: Request, entity_name: str):
        """
        Edit an existing entity in the knowledge graph.

        Request body:
        {
            "entity_name": "New Entity Name",  // optional, for renaming
            "entity_type": "new_type",  // optional
            "description": "New description"  // optional
        }
        """
        try:
            data = await request.json()
            logger.info(f"Editing entity: {entity_name}")

            # Call LightRAG's edit_entity method
            result = await kng_instance.rag.lightrag.aedit_entity(
                entity_name,
                data
            )

            return JSONResponse({
                "message": "Entity updated successfully",
                "entity": result
            })

        except Exception as e:
            logger.error(f"Error editing entity: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error editing entity: {str(e)}")


    @api.delete("/entities/{entity_name:path}")
    async def delete_entity(request: Request, entity_name: str):
        """
        Delete an entity and all its relationships from the knowledge graph.
        """
        try:
            logger.info(f"Deleting entity: {entity_name}")

            # Call LightRAG's delete_by_entity method
            result = await kng_instance.rag.lightrag.adelete_by_entity(entity_name)

            # Convert result to serializable format
            result_dict = {
                "entity_name": entity_name,
                "status": str(result) if result else "deleted"
            }

            return JSONResponse({
                "message": "Entity deleted successfully",
                "result": result_dict
            })

        except Exception as e:
            logger.error(f"Error deleting entity: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting entity: {str(e)}")


    # ========== Relation CRUD Operations ==========

    @api.post("/relations")
    async def create_relation(request: Request):
        """
        Create a new relation between two entities.

        Request body:
        {
            "source": "Source Entity Name",
            "target": "Target Entity Name",
            "description": "Relation description",  // optional
            "keywords": "keyword1 keyword2",  // optional
            "weight": 1.0  // optional
        }
        """
        try:
            data = await request.json()
            source = data.get("source")
            target = data.get("target")

            if not source or not target:
                raise HTTPException(status_code=400, detail="source and target are required")

            description = data.get("description", "")
            keywords = data.get("keywords", "")
            weight = data.get("weight", 1.0)
            file_path = data.get("file_path", "").lstrip("/")

            logger.info(f"Creating relation: {source} -> {target}, file_path: {file_path!r}")

            # Call LightRAG's create_relation method
            result = await kng_instance.rag.lightrag.acreate_relation(
                source,
                target,
                {
                    "description": description,
                    "keywords": keywords,
                    "weight": weight,
                    "file_path": file_path if file_path else "manual_creation"
                }
            )

            return JSONResponse({
                "message": "Relation created successfully",
                "relation": result
            }, status_code=201)

        except Exception as e:
            logger.error(f"Error creating relation: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error creating relation: {str(e)}")


    @api.put("/relations")
    async def edit_relation(request: Request):
        """
        Edit an existing relation between two entities.

        Request body:
        {
            "source": "Source Entity Name",
            "target": "Target Entity Name",
            "description": "New description",  // optional
            "keywords": "new keywords",  // optional
            "weight": 2.0  // optional
        }
        """
        try:
            data = await request.json()
            source = data.get("source")
            target = data.get("target")

            if not source or not target:
                raise HTTPException(status_code=400, detail="source and target are required")

            logger.info(f"Editing relation: {source} -> {target}")

            # Call LightRAG's edit_relation method
            result = await kng_instance.rag.lightrag.aedit_relation(
                source,
                target,
                data
            )

            return JSONResponse({
                "message": "Relation updated successfully",
                "relation": result
            })

        except Exception as e:
            logger.error(f"Error editing relation: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error editing relation: {str(e)}")


    @api.delete("/relations")
    async def delete_relation(request: Request):
        """
        Delete a relation between two entities.

        Query parameters:
        - source: Source entity name
        - target: Target entity name
        """
        try:
            source = request.query_params.get("source")
            target = request.query_params.get("target")

            if not source or not target:
                raise HTTPException(status_code=400, detail="source and target are required")

            logger.info(f"Deleting relation: {source} -> {target}")

            # Call LightRAG's delete_by_relation method
            result = await kng_instance.rag.lightrag.adelete_by_relation(source, target)

            # Convert result to serializable format
            result_dict = {
                "source": source,
                "target": target,
                "status": str(result) if result else "deleted"
            }

            return JSONResponse({
                "message": "Relation deleted successfully",
                "result": result_dict
            })

        except Exception as e:
            logger.error(f"Error deleting relation: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting relation: {str(e)}")

    @api.get("/system_prompt")
    async def get_system_prompt(request: Request):
        """
        Get the system prompt used by the kng instance.
        """
        try:
            system_prompt = kng_instance.system_prompt
            return JSONResponse({
                "system_prompt": system_prompt
            })
        except Exception as e:
            logger.error(f"Error getting system prompt: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting system prompt: {str(e)}")

    # ========== Chunk Operations ==========

    @api.get("/chunks/file/{file_path:path}")
    async def get_chunks(request: Request, file_path: str):
        """
        Get chunks for a specific file.

        Path parameter:
        - file_path: Path to the file to get chunks for (can include subdirectories)

        The endpoint iterates over all chunks in the text_chunks storage and
        filters by the file_path field stored in each chunk's metadata.

        When a scan is in progress, reads directly from disk to show chunks
        that have been persisted by the scan subprocess.
        """
        try:
            if not file_path or file_path.strip() == "":
                raise HTTPException(status_code=400, detail="file_path parameter is required and cannot be empty")

            logger.info(f"Getting chunks for file: {file_path}")

            import os as _os
            from lightrag.utils import load_json as _load_json

            normalized_requested_path = _normalize_index_file_path(file_path)
            requested_basename = _index_file_basename(
                normalized_requested_path
            )
            requested_logical_material = _logical_material_key(
                normalized_requested_path
            )

            file_chunks = []

            def _match_chunk_path(chunk_file_path: str) -> bool:
                """Match chunk file_path against requested path.
                Tries exact match first, then basename match (for use_full_path=False).
                """
                if not chunk_file_path:
                    return False
                normalized_chunk_path = _normalize_index_file_path(
                    chunk_file_path
                )
                # Exact match
                if normalized_chunk_path == normalized_requested_path:
                    return True
                if (
                    requested_logical_material
                    and _logical_material_key(normalized_chunk_path)
                    == requested_logical_material
                ):
                    return True
                # Basename match (handles use_full_path=False case)
                if _index_file_basename(normalized_chunk_path) == requested_basename:
                    return True
                return False

            if scan_manager.is_scanning:
                text_chunks_storage = kng_instance.rag.lightrag.text_chunks
                json_file = getattr(text_chunks_storage, '_file_name', None)
                if json_file and _os.path.exists(json_file):
                    try:
                        disk_data = _load_json(json_file) or {}
                        for chunk_id, chunk_data in disk_data.items():
                            chunk_file_path = chunk_data.get("file_path", "")
                            if _match_chunk_path(chunk_file_path):
                                file_chunks.append({
                                    "id": chunk_id,
                                    "content": chunk_data.get("content", ""),
                                    "enabled": chunk_data.get("enabled", True),
                                    "file_path": chunk_file_path,
                                    "page_number": chunk_data.get("page_number", 0)
                                })
                    except Exception as disk_error:
                        logger.warning(f"Failed to read chunks from disk: {disk_error}")
            else:
                text_chunks_storage = kng_instance.rag.lightrag.text_chunks
                try:
                    async with text_chunks_storage._storage_lock:
                        for chunk_id, chunk_data in text_chunks_storage._data.items():
                            chunk_file_path = chunk_data.get("file_path", "")
                            if _match_chunk_path(chunk_file_path):
                                file_chunks.append({
                                    "id": chunk_id,
                                    "content": chunk_data.get("content", ""),
                                    "enabled": chunk_data.get("enabled", True),
                                    "file_path": chunk_file_path,
                                    "page_number": chunk_data.get("page_number", 0)
                                })
                except Exception as storage_error:
                    logger.warning(f"Storage access error: {str(storage_error)}")
                    logger.error(traceback.format_exc())

                if not file_chunks:
                    json_file = getattr(text_chunks_storage, '_file_name', None)
                    if json_file and _os.path.exists(json_file):
                        try:
                            disk_data = _load_json(json_file) or {}
                            for chunk_id, chunk_data in disk_data.items():
                                chunk_file_path = chunk_data.get("file_path", "")
                                if _match_chunk_path(chunk_file_path):
                                    file_chunks.append({
                                        "id": chunk_id,
                                        "content": chunk_data.get("content", ""),
                                        "enabled": chunk_data.get("enabled", True),
                                        "file_path": chunk_file_path,
                                        "page_number": chunk_data.get("page_number", 0)
                                    })
                            if file_chunks:
                                logger.info(f"Fallback to disk: found {len(file_chunks)} chunks for {file_path}")
                        except Exception as disk_error:
                            logger.warning(f"Failed to read chunks from disk fallback: {disk_error}")

            return JSONResponse({
                "chunks": file_chunks
            })

        except HTTPException:
            # Re-raise HTTP exceptions (like the 400 for empty file_path)
            raise
        except Exception as e:
            logger.error(f"Error getting chunks: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting chunks: {str(e)}")

    @api.post("/chunks")
    async def update_chunks(request: Request):
        """
        Update chunks.

        Request body:
        {
            "updates": [
                {
                    "id": "chunk_id",
                    "enabled": true/false,
                    "content": "updated content"
                }
            ]
        }
        """
        try:
            data = await request.json()
            updates = data.get("updates", [])

            logger.info(f"Updating {len(updates)} chunks")

            # Get the text chunks storage
            text_chunks_storage = kng_instance.rag.lightrag.text_chunks

            for update in updates:
                chunk_id = update.get("id")
                enabled = update.get("enabled")
                content = update.get("content")

                if not chunk_id:
                    continue

                # Get the existing chunk data
                existing_chunk = await text_chunks_storage.get_by_id(chunk_id)
                if existing_chunk:
                    # Update the content if provided
                    if content is not None:
                        existing_chunk["content"] = content

                    # Update the enabled status if provided
                    if enabled is not None:
                        existing_chunk["enabled"] = enabled

                    # Update the update timestamp
                    existing_chunk["update_time"] = int(time.time())

                    # Update the chunk in storage
                    await text_chunks_storage.upsert({chunk_id: existing_chunk})

            await text_chunks_storage.index_done_callback()
            try:
                await rebuild_bm25_index(kng_instance.rag.lightrag)
            except Exception as exc:
                logger.warning("Failed to refresh BM25 index after chunk update: %s", exc)

            return JSONResponse({
                "message": f"Updated {len(updates)} chunks successfully"
            })

        except Exception as e:
            logger.error(f"Error updating chunks: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error updating chunks: {str(e)}")

    @api.post("/chunks/add")
    async def add_chunk(request: Request):
        """
        Add a new chunk.

        Request body:
        {
            "content": "chunk content",
            "file_path": "path/to/file"  // optional
        }
        """
        try:
            data = await request.json()
            content = data.get("content")
            file_path = data.get("file_path", "")

            if not content:
                raise HTTPException(status_code=400, detail="content is required")

            logger.info(f"Adding new chunk for file: {file_path}")

            # Generate a unique ID for the chunk
            chunk_id = f"chunk-{compute_mdhash_id(content + str(time.time()))}"

            # Prepare chunk data
            chunk_data = {
                "content": content,
                "file_path": file_path,
                "enabled": True,  # New chunks are enabled by default
                "tokens": len(content.split()),  # Approximate token count
                "chunk_order_index": 0,  # Default order index
                "create_time": int(time.time()),
                "update_time": int(time.time())
            }

            # Get the text chunks storage and add the chunk
            text_chunks_storage = kng_instance.rag.lightrag.text_chunks
            await text_chunks_storage.upsert({chunk_id: chunk_data})

            await text_chunks_storage.index_done_callback()
            try:
                await rebuild_bm25_index(kng_instance.rag.lightrag)
            except Exception as exc:
                logger.warning("Failed to refresh BM25 index after chunk add: %s", exc)

            return JSONResponse({
                "message": "Chunk added successfully",
                "chunk_id": chunk_id
            })

        except Exception as e:
            logger.error(f"Error adding chunk: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error adding chunk: {str(e)}")

    @api.post("/chunks/delete")
    async def delete_chunk(request: Request):
        """
        Delete a chunk.

        Request body:
        {
            "chunk_id": "id_of_chunk_to_delete"
        }
        """
        try:
            data = await request.json()
            chunk_id = data.get("chunk_id")

            if not chunk_id:
                raise HTTPException(status_code=400, detail="chunk_id is required")

            logger.info(f"Deleting chunk: {chunk_id}")

            # Get the text chunks storage and delete the chunk
            text_chunks_storage = kng_instance.rag.lightrag.text_chunks

            # Delete the chunk from storage
            await text_chunks_storage.delete([chunk_id])

            await text_chunks_storage.index_done_callback()
            try:
                await rebuild_bm25_index(kng_instance.rag.lightrag)
            except Exception as exc:
                logger.warning("Failed to refresh BM25 index after chunk delete: %s", exc)

            return JSONResponse({
                "message": "Chunk deleted successfully",
                "chunk_id": chunk_id
            })

        except Exception as e:
            logger.error(f"Error deleting chunk: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting chunk: {str(e)}")

    @api.get("/config/model")
    async def get_model_config(request: Request):
        """Get current model configuration
        
        For each parameter of each model type:
        - If user has configured it via Web UI, return full value (visible)
        - If using default value from startup, mask sensitive info
        """
        try:
            llm_params = kng_instance._get_llm_model_params()
            vision_params = kng_instance._get_vision_model_params()
            embedding_params = kng_instance._get_embedding_params()

            # Get per-parameter flags (default to False if not set)
            llm_flags = user_config_flags.get("llm", {}) if user_config_flags else {}
            vision_flags = user_config_flags.get("vision", {}) if user_config_flags else {}
            embedding_flags = user_config_flags.get("embedding", {}) if user_config_flags else {}
            
            config = {
                "llm": {
                    "model": llm_params.get("model") if llm_flags.get("model", False) else "",
                    "base_url": llm_params.get("base_url") if llm_flags.get("base_url", False) else "",
                    "api_key": llm_params.get("api_key") if llm_flags.get("api_key", False) else ("***" if llm_params.get("api_key") else ""),
                    "max_tokens": llm_params.get("max_tokens") if llm_flags.get("max_tokens", False) else None,
                },
                "vision": {
                    "model": vision_params.get("model") if vision_flags.get("model", False) else "",
                    "base_url": vision_params.get("base_url") if vision_flags.get("base_url", False) else "",
                    "api_key": vision_params.get("api_key") if vision_flags.get("api_key", False) else ("***" if vision_params.get("api_key") else ""),
                    "max_tokens": vision_params.get("max_tokens") if vision_flags.get("max_tokens", False) else None,
                },
                "embedding": {
                    "model": embedding_params.get("model") if embedding_flags.get("model", False) else "",
                    "base_url": embedding_params.get("base_url") if embedding_flags.get("base_url", False) else "",
                    "api_key": embedding_params.get("api_key") if embedding_flags.get("api_key", False) else ("***" if embedding_params.get("api_key") else ""),
                    "max_token_size": embedding_params.get("max_token_size") if embedding_flags.get("max_token_size", False) else None,
                },
            }

            return JSONResponse(config)
        except Exception as e:
            logger.error(f"Error getting model config: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting model config: {str(e)}")

    @api.post("/config/model")
    async def update_model_config(request: Request):
        """Update model configuration

        Request body:
        {
            "llm": {
                "model": "gpt-4",
                "base_url": "https://api.openai.com/v1",
                "api_key": "sk-..."
            },
            "vision": { ... },
            "embedding": { ... }
        }

        Note: Only non-empty values are marked as user-configured.
        """
        try:
            data = await request.json()

            # Get current params to preserve values when empty
            current_llm_params = kng_instance._get_llm_model_params()
            current_vision_params = kng_instance._get_vision_model_params()
            current_embedding_params = kng_instance._get_embedding_params()

            # Initialize flags if needed
            nonlocal user_config_flags
            if user_config_flags is None:
                user_config_flags = {
                    "llm": {"model": False, "api_key": False, "base_url": False, "max_tokens": False},
                    "vision": {"model": False, "api_key": False, "base_url": False, "max_tokens": False},
                    "embedding": {"model": False, "api_key": False, "base_url": False, "max_token_size": False},
                }

            # Validate and update LLM config
            if "llm" in data:
                llm_config = data["llm"]
                if "model" in llm_config and llm_config["model"]:
                    api_key = llm_config.get("api_key", "")
                    base_url = llm_config.get("base_url", "")
                    max_tokens = llm_config.get("max_tokens")

                    # Keep current value if new value is empty or masked
                    if not api_key or api_key == "***":
                        api_key = current_llm_params.get("api_key")
                    else:
                        user_config_flags["llm"]["api_key"] = True  # Mark as user-configured

                    if not base_url:
                        base_url = current_llm_params.get("base_url")
                    else:
                        user_config_flags["llm"]["base_url"] = True  # Mark as user-configured

                    if max_tokens is None:
                        max_tokens = current_llm_params.get("max_tokens")
                    else:
                        user_config_flags["llm"]["max_tokens"] = True

                    # Model name is always required, mark as user-configured
                    user_config_flags["llm"]["model"] = True

                    def make_llm_model_func(model=llm_config.get("model"),
                                          base_url=base_url,
                                          api_key=api_key,
                                          max_tokens=max_tokens):
                        def llm_model_func():
                            return {
                                'model': model,
                                'api_key': api_key,
                                'base_url': base_url,
                                'max_tokens': max_tokens,
                            }
                        return llm_model_func

                    kng_instance._llm_model_func = make_llm_model_func()
                    logger.info(f"Updated LLM model config: model={llm_config.get('model')}")

            # Validate and update vision config
            if "vision" in data:
                vision_config = data["vision"]
                if "model" in vision_config and vision_config["model"]:
                    api_key = vision_config.get("api_key", "")
                    base_url = vision_config.get("base_url", "")
                    max_tokens = vision_config.get("max_tokens")

                    if not api_key or api_key == "***":
                        api_key = current_vision_params.get("api_key")
                    else:
                        user_config_flags["vision"]["api_key"] = True

                    if not base_url:
                        base_url = current_vision_params.get("base_url")
                    else:
                        user_config_flags["vision"]["base_url"] = True

                    if max_tokens is None:
                        max_tokens = current_vision_params.get("max_tokens")
                    else:
                        user_config_flags["vision"]["max_tokens"] = True

                    user_config_flags["vision"]["model"] = True

                    def make_vision_model_func(model=vision_config.get("model"),
                                             base_url=base_url,
                                             api_key=api_key,
                                             max_tokens=max_tokens):
                        def vision_model_func():
                            return {
                                'model': model,
                                'api_key': api_key,
                                'base_url': base_url,
                                'max_tokens': max_tokens,
                            }
                        return vision_model_func

                    kng_instance._vision_model_func = make_vision_model_func()
                    logger.info(f"Updated vision model config: model={vision_config.get('model')}")

            # Validate and update embedding config
            if "embedding" in data:
                embedding_config = data["embedding"]
                if "model" in embedding_config and embedding_config["model"]:
                    api_key = embedding_config.get("api_key", "")
                    base_url = embedding_config.get("base_url", "")
                    max_token_size = embedding_config.get("max_token_size")

                    if not api_key or api_key == "***":
                        api_key = current_embedding_params.get("api_key")
                    else:
                        user_config_flags["embedding"]["api_key"] = True

                    if not base_url:
                        base_url = current_embedding_params.get("base_url")
                    else:
                        user_config_flags["embedding"]["base_url"] = True

                    if max_token_size is None:
                        max_token_size = current_embedding_params.get("max_token_size")
                    else:
                        user_config_flags["embedding"]["max_token_size"] = True

                    user_config_flags["embedding"]["model"] = True

                    def make_embedding_func(model=embedding_config.get("model"),
                                          base_url=base_url,
                                          api_key=api_key,
                                          max_token_size=max_token_size):
                        def embedding_func():
                            return {
                                'model': model,
                                'api_key': api_key,
                                'base_url': base_url,
                                'max_token_size': max_token_size,
                            }
                        return embedding_func

                    kng_instance._embedding_func = make_embedding_func()
                    logger.info(f"Updated embedding model config: model={embedding_config.get('model')}")

            logger.info(f"User configuration flags saved: {user_config_flags}")

            return JSONResponse({"message": "Model configuration updated successfully"})
        except Exception as e:
            logger.error(f"Error updating model config: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error updating model config: {str(e)}")

    @api.post("/config/model/reset")
    async def reset_to_default_model_config(request: Request):
        """Reset model configuration to default (from startup command line args and environment variables)"""
        try:
            if default_config is None:
                raise HTTPException(status_code=404, detail="Default configuration not available")

            # Validate and update LLM config
            llm_config = default_config["llm"]
            if "model" in llm_config and llm_config["model"]:
                def make_llm_model_func(model=llm_config.get("model"),
                                      base_url=llm_config.get("base_url"),
                                      api_key=llm_config.get("api_key"),
                                      max_tokens=llm_config.get("max_tokens")):
                    def llm_model_func():
                        return {
                            'model': model,
                            'api_key': api_key,
                            'base_url': base_url,
                            'max_tokens': max_tokens,
                        }
                    return llm_model_func

                kng_instance._llm_model_func = make_llm_model_func()
                logger.info(f"Reset LLM model config to default: {llm_config}")

            # Validate and update vision config
            vision_config = default_config["vision"]
            if "model" in vision_config and vision_config["model"]:
                def make_vision_model_func(model=vision_config.get("model"),
                                         base_url=vision_config.get("base_url"),
                                         api_key=vision_config.get("api_key"),
                                         max_tokens=vision_config.get("max_tokens")):
                    def vision_model_func():
                        return {
                            'model': model,
                            'api_key': api_key,
                            'base_url': base_url,
                            'max_tokens': max_tokens,
                        }
                    return vision_model_func

                kng_instance._vision_model_func = make_vision_model_func()
                logger.info(f"Reset vision model config to default: {vision_config}")

            # Validate and update embedding config
            embedding_config = default_config["embedding"]
            if "model" in embedding_config and embedding_config["model"]:
                def make_embedding_func(model=embedding_config.get("model"),
                                      base_url=embedding_config.get("base_url"),
                                      api_key=embedding_config.get("api_key"),
                                      max_token_size=embedding_config.get("max_token_size")):
                    def embedding_func():
                        return {
                            'model': model,
                            'api_key': api_key,
                            'base_url': base_url,
                            'max_token_size': max_token_size,
                        }
                    return embedding_func

                kng_instance._embedding_func = make_embedding_func()
                logger.info(f"Reset embedding model config to default: {embedding_config}")

            # Clear user config flags so values become masked again
            nonlocal user_config_flags
            user_config_flags = None
            logger.info("User configuration flags cleared - values will be masked in subsequent GET requests")

            return JSONResponse({"message": "Model configuration reset to default successfully"})
        except Exception as e:
            logger.error(f"Error resetting model config: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error resetting model config: {str(e)}")

    @api.post("/config/model/reset/{model_type}/{param_name}")
    async def reset_single_parameter(request: Request, model_type: str, param_name: str):
        """Reset a single parameter to its default value

        model_type: "llm", "vision", or "embedding"
        param_name: "model", "api_key", "base_url", "max_tokens", or "max_token_size"
        """
        nonlocal default_config

        try:
            if default_config is None:
                raise HTTPException(status_code=500, detail="Default configuration not initialized")

            if model_type not in default_config:
                raise HTTPException(status_code=400, detail=f"Invalid model type: {model_type}")

            valid_params = ["model", "api_key", "base_url", "max_tokens", "max_token_size"]
            if param_name not in valid_params:
                raise HTTPException(status_code=400, detail=f"Invalid parameter name: {param_name}")

            # Get the default value
            default_value = default_config[model_type].get(param_name)

            # Get current params
            if model_type == "llm":
                current_params = kng_instance._get_llm_model_params()
            elif model_type == "vision":
                current_params = kng_instance._get_vision_model_params()
            else:
                current_params = kng_instance._get_embedding_params()

            # Update the specific parameter to default value
            updated_params = {
                "model": default_value if param_name == "model" else current_params.get("model"),
                "api_key": default_value if param_name == "api_key" else current_params.get("api_key"),
                "base_url": default_value if param_name == "base_url" else current_params.get("base_url"),
            }
            # Add token limit params based on model type
            if model_type in ("llm", "vision"):
                updated_params["max_tokens"] = default_value if param_name == "max_tokens" else current_params.get("max_tokens")
            if model_type == "embedding":
                updated_params["max_token_size"] = default_value if param_name == "max_token_size" else current_params.get("max_token_size")

            # Create new model function with updated params
            if model_type == "llm":
                def make_llm_model_func(model=updated_params["model"],
                                      base_url=updated_params["base_url"],
                                      api_key=updated_params["api_key"],
                                      max_tokens=updated_params.get("max_tokens")):
                    def llm_model_func():
                        return {
                            'model': model,
                            'api_key': api_key,
                            'base_url': base_url,
                            'max_tokens': max_tokens,
                        }
                    return llm_model_func
                kng_instance._llm_model_func = make_llm_model_func()
            elif model_type == "vision":
                def make_vision_model_func(model=updated_params["model"],
                                         base_url=updated_params["base_url"],
                                         api_key=updated_params["api_key"],
                                         max_tokens=updated_params.get("max_tokens")):
                    def vision_model_func():
                        return {
                            'model': model,
                            'api_key': api_key,
                            'base_url': base_url,
                            'max_tokens': max_tokens,
                        }
                    return vision_model_func
                kng_instance._vision_model_func = make_vision_model_func()
            else:
                def make_embedding_func(model=updated_params["model"],
                                      base_url=updated_params["base_url"],
                                      api_key=updated_params["api_key"],
                                      max_token_size=updated_params.get("max_token_size")):
                    def embedding_func():
                        return {
                            'model': model,
                            'api_key': api_key,
                            'base_url': base_url,
                            'max_token_size': max_token_size,
                        }
                    return embedding_func
                kng_instance._embedding_func = make_embedding_func()

            # Clear the flag for this specific parameter
            if user_config_flags and model_type in user_config_flags:
                user_config_flags[model_type][param_name] = False

            logger.info(f"Reset {model_type}.{param_name} to default: {default_value}")

            # Return the reset value (mask api_key)
            display_value = default_value
            if param_name == "api_key" and default_value:
                display_value = "***"

            return JSONResponse({
                "message": f"Parameter {param_name} of {model_type} reset to default successfully",
                "model_type": model_type,
                "param_name": param_name,
                "value": display_value
            })
        except Exception as e:
            logger.error(f"Error resetting parameter: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error resetting parameter: {str(e)}")

    # ========== Scan Configuration Operations ==========

    @api.get("/config/scan")
    async def get_scan_config(request: Request):
        """Get current scan configuration.

        Returns the scan config that will be used for the next scan.
        If a scan has been run, returns the last used config.
        Otherwise returns defaults from CLI args/environment variables.
        """
        try:
            if kng_instance._last_scan_config:
                scan_config = {
                    "enable_image": kng_instance._last_scan_config.get("enable_image", True),
                    "enable_table": kng_instance._last_scan_config.get("enable_table", True),
                    "enable_equation": kng_instance._last_scan_config.get("enable_equation", True),
                    "parser": kng_instance._last_scan_config.get("parser"),
                    "mineru_api_url": kng_instance._last_scan_config.get("mineru_api_url"),
                    "docling_api_url": kng_instance._last_scan_config.get("docling_api_url"),
                    "skip_entity_extraction": kng_instance._last_scan_config.get("skip_entity_extraction", False),
                }
            else:
                scan_config = dict(default_scan_config)
            return JSONResponse(scan_config)
        except Exception as e:
            logger.error(f"Error getting scan config: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting scan config: {str(e)}")

    @api.post("/config/scan")
    async def update_scan_config(request: Request):
        """Update scan configuration at runtime.

        Request body (all fields optional, only provided fields are updated):
        {
            "enable_image": true,
            "enable_table": true,
            "enable_equation": true,
            "parser": "hybrid",
            "mineru_api_url": "http://...",
            "docling_api_url": "http://...",
            "skip_entity_extraction": false
        }

        The updated config is persisted to status.json and will be used
        for the next scan started from the Web UI.
        """
        try:
            data = await request.json()

            # Start with current config (or defaults if none exists)
            if kng_instance._last_scan_config:
                current = dict(kng_instance._last_scan_config)
            else:
                current = dict(default_scan_config)
                current["is_force"] = False

            # Update only provided fields
            if "enable_image" in data:
                current["enable_image"] = bool(data["enable_image"])
            if "enable_table" in data:
                current["enable_table"] = bool(data["enable_table"])
            if "enable_equation" in data:
                current["enable_equation"] = bool(data["enable_equation"])
            if "parser" in data:
                current["parser"] = data["parser"]
            if "mineru_api_url" in data:
                current["mineru_api_url"] = data["mineru_api_url"]
            if "docling_api_url" in data:
                current["docling_api_url"] = data["docling_api_url"]
            if "skip_entity_extraction" in data:
                current["skip_entity_extraction"] = bool(data["skip_entity_extraction"])

            # Persist the updated config
            kng_instance._last_scan_config = current
            kng_instance.save_status()

            logger.info(f"Scan config updated and persisted: {current}")

            # Return the updated config (excluding is_force, which is scan-start-specific)
            response_config = {
                "enable_image": current.get("enable_image", True),
                "enable_table": current.get("enable_table", True),
                "enable_equation": current.get("enable_equation", True),
                "parser": current.get("parser"),
                "mineru_api_url": current.get("mineru_api_url"),
                "docling_api_url": current.get("docling_api_url"),
                "skip_entity_extraction": current.get("skip_entity_extraction", False),
            }

            return JSONResponse({
                "message": "Scan configuration updated successfully",
                "scan_config": response_config,
            })
        except Exception as e:
            logger.error(f"Error updating scan config: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error updating scan config: {str(e)}")

    @api.post("/config/scan/reset")
    async def reset_scan_config(request: Request):
        """Reset scan configuration to defaults (from CLI args and environment variables)."""
        try:
            kng_instance._last_scan_config = dict(default_scan_config)
            kng_instance._last_scan_config["is_force"] = False
            kng_instance.save_status()

            logger.info(f"Scan config reset to defaults: {default_scan_config}")

            response_config = dict(default_scan_config)

            return JSONResponse({
                "message": "Scan configuration reset to default successfully",
                "scan_config": response_config,
            })
        except Exception as e:
            logger.error(f"Error resetting scan config: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error resetting scan config: {str(e)}")

    # ========== Bot (Agent) Operations ==========

    def _session_mgr():
        return kng_instance.bot._loop.sessions

    def _bot_session_key(user_id: str, client_key: str) -> str:
        return f"user:{user_id}:{client_key}"

    def _client_bot_session_key(user_id: str, stored_key: str) -> Optional[str]:
        prefix = f"user:{user_id}:"
        return stored_key[len(prefix):] if stored_key.startswith(prefix) else None

    @api.get("/bot/sessions")
    async def list_bot_sessions(request: Request):
        user_id = _current_user(request)["id"]
        sessions = []
        for item in _session_mgr().list_sessions():
            client_key = _client_bot_session_key(user_id, item.get("key", ""))
            if client_key is not None:
                sessions.append({**item, "key": client_key, "path": None})
        return JSONResponse({"sessions": sessions})

    @api.get("/bot/sessions/{session_key:path}/messages")
    async def get_bot_session_messages(session_key: str, request: Request):
        mgr = _session_mgr()
        session_key = _bot_session_key(_current_user(request)["id"], session_key)
        session = mgr.get_or_create(session_key)
        messages = []
        for m in session.messages:
            role = m.get("role")
            if role == "user":
                messages.append({"role": "user", "content": m.get("content") or ""})
            elif role == "assistant":
                msg = {"role": "assistant", "content": m.get("content") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {"name": tc["function"]["name"], "input": tc["function"].get("arguments", "")}
                        for tc in m["tool_calls"]
                    ]
                messages.append(msg)
            elif role == "tool":
                messages.append({"role": "tool", "content": m.get("content") or ""})
        return JSONResponse({"messages": messages})

    @api.delete("/bot/sessions/{session_key:path}")
    async def delete_bot_session(session_key: str, request: Request):
        mgr = _session_mgr()
        session_key = _bot_session_key(_current_user(request)["id"], session_key)
        path = mgr._get_session_path(session_key)
        mgr.invalidate(session_key)
        if path.exists():
            path.unlink()
        return JSONResponse({"message": f"Session '{session_key}' deleted"})

    @api.post("/bot/sessions/{session_key:path}/clear")
    async def clear_bot_session(session_key: str, request: Request):
        mgr = _session_mgr()
        session_key = _bot_session_key(_current_user(request)["id"], session_key)
        session = mgr.get_or_create(session_key)
        session.clear()
        mgr.save(session)
        return JSONResponse({"message": f"Session '{session_key}' cleared"})

    @api.get("/bot/sessions/{session_key:path}/status")
    async def bot_session_status(session_key: str, request: Request):
        session_key = _bot_session_key(_current_user(request)["id"], session_key)
        running = session_key in kng_instance._bot_running
        return JSONResponse({"running": running})

    @api.get("/bot/system_prompt")
    async def get_bot_system_prompt():
        """Get the bot's custom system prompt (persisted in status.json, written to SOUL.md)."""
        try:
            return JSONResponse({"system_prompt": kng_instance.bot_system_prompt})
        except Exception as e:
            logger.error(f"Error getting bot system prompt: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))

    @api.post("/bot/system_prompt")
    async def update_bot_system_prompt(request: Request):
        """Update the bot's custom system prompt. Persists to status.json and writes SOUL.md.

        Request body: { "system_prompt": "..." }
        """
        try:
            data = await request.json()
            prompt = data.get("system_prompt", "")
            kng_instance.update_bot_system_prompt(prompt)
            return JSONResponse({"message": "Bot system prompt updated", "system_prompt": prompt})
        except Exception as e:
            logger.error(f"Error updating bot system prompt: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))

    def _cleanup_uploads(paths: list[str], session_key: str) -> None:
        """Remove uploaded files after they've been used by the bot."""
        for p in paths:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass
        if session_key in _bot_uploads:
            _bot_uploads[session_key] = [
                p for p in _bot_uploads[session_key] if p not in set(paths)
            ]

    def _cleanup_session_uploads(session_key: str) -> None:
        """Clean up all remaining uploads for a session (e.g. on WS disconnect)."""
        import shutil
        paths = _bot_uploads.pop(session_key, [])
        for p in paths:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass
        upload_key = hashlib.sha256(session_key.encode("utf-8")).hexdigest()
        uploads_base = Path(kng_instance.data_dir) / "bot_workspace" / "uploads" / upload_key
        if uploads_base.exists():
            shutil.rmtree(str(uploads_base), ignore_errors=True)

    @api.post("/bot/upload")
    async def bot_upload_files(request: Request):
        """Upload files for AgentPane Q&A. Files are saved to a temp directory
        and their paths returned for use with the /bot/ws media_paths field."""
        import shutil as _shutil

        form = await request.form()
        user_id = _current_user(request)["id"]
        session_key = form.get("session_key", "default")
        if hasattr(session_key, 'read'):
            session_key = "default"
        session_key = _bot_session_key(user_id, str(session_key))

        upload_key = hashlib.sha256(session_key.encode("utf-8")).hexdigest()
        upload_dir = Path(kng_instance.data_dir) / "bot_workspace" / "uploads" / upload_key / datetime.now().strftime("%Y%m%d_%H%M%S")
        upload_dir.mkdir(parents=True, exist_ok=True)

        saved_paths = []
        for key, value in form.multi_items():
            if key == "session_key":
                continue
            if not hasattr(value, 'filename') or not value.filename:
                continue
            filename = Path(value.filename).name
            dest = upload_dir / filename
            raw = await value.read()
            dest.write_bytes(raw)
            saved_paths.append(str(dest.resolve()))
            logger.info(f"Bot upload: saved {filename} ({len(raw)} bytes)")

        if not saved_paths:
            raise HTTPException(status_code=400, detail="No files provided")

        if session_key not in _bot_uploads:
            _bot_uploads[session_key] = []
        _bot_uploads[session_key].extend(saved_paths)

        return JSONResponse({"paths": saved_paths})

    @api.websocket("/bot/ws/{session_key:path}")
    async def bot_ws(websocket: WebSocket, session_key: str):
        user = get_auth_db().user_for_session(
            websocket.cookies.get(auth_cookie_name)
        )
        if not user:
            await websocket.close(code=4401, reason="Authentication required")
            return
        session_key = _bot_session_key(user["id"], session_key)
        await websocket.accept()
        # If a task is already running for this session, resume consuming its queue
        if session_key in kng_instance._bot_running:
            await kng_instance.consume_bot_queue(session_key, websocket)
        soul_modified = False
        try:
            while True:
                data = await websocket.receive_json()
                message = data.get("message", "")
                if not message:
                    continue
                _record_user_activity(
                    user,
                    "bot_question",
                    target_type="bot_session",
                    target_id=session_key,
                    content={"question": message},
                )
                # If context_files provided, inject them into SOUL.md so the bot's
                # system prompt includes guidance on how to think about and use these files
                context_files = data.get("context_files")
                if context_files:
                    kng_instance.inject_context_files_to_soul(context_files)
                    soul_modified = True
                media_paths = data.get("media_paths")
                asyncio.create_task(kng_instance.run_bot_task(message, session_key, media_paths=media_paths))
                await kng_instance.consume_bot_queue(session_key, websocket)
                # Clean up uploaded media files after task completes
                if media_paths:
                    _cleanup_uploads(media_paths, session_key)
                # Restore SOUL.md to the user's original system prompt after the task completes
                if soul_modified:
                    kng_instance.restore_soul_md()
                    soul_modified = False
        except Exception:
            pass
        finally:
            # Always restore SOUL.md if it was modified (e.g. WS disconnected)
            if soul_modified:
                kng_instance.restore_soul_md()
            # Clean up any remaining uploads for this session
            _cleanup_session_uploads(session_key)

    # ========== Chat Persistence API ==========

    @api.get("/chat/sessions")
    async def list_chat_sessions(request: Request):
        """获取所有对话会话列表"""
        try:
            db = get_chat_db()
            sessions = db.list_sessions(_current_user(request)["id"])
            return JSONResponse({"sessions": sessions})
        except Exception as e:
            logger.error(f"Error listing chat sessions: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error listing chat sessions: {str(e)}")

    @api.post("/chat/sessions")
    async def create_chat_session(request: Request):
        """创建新的对话会话"""
        try:
            data = await request.json()
            session_id = data.get("session_id", str(uuid.uuid4()))
            title = data.get("title", "新对话")

            db = get_chat_db()
            session = db.create_session(
                session_id, _current_user(request)["id"], title
            )
            return JSONResponse({"session": session})
        except Exception as e:
            logger.error(f"Error creating chat session: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error creating chat session: {str(e)}")

    @api.get("/chat/sessions/{session_id}")
    async def get_chat_session(session_id: str, request: Request):
        """获取单个对话会话"""
        try:
            db = get_chat_db()
            session = db.get_session(session_id, _current_user(request)["id"])
            if not session:
                raise HTTPException(status_code=404, detail="Session not found")
            return JSONResponse({"session": session})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error getting chat session: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting chat session: {str(e)}")

    @api.put("/chat/sessions/{session_id}")
    async def update_chat_session(session_id: str, request: Request):
        """更新对话会话标题"""
        try:
            data = await request.json()
            title = data.get("title")

            db = get_chat_db()
            success = db.update_session_title(
                session_id, _current_user(request)["id"], title
            )
            if not success:
                raise HTTPException(status_code=404, detail="Session not found")
            return JSONResponse({"message": "Session updated successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error updating chat session: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error updating chat session: {str(e)}")

    @api.delete("/chat/sessions/{session_id}")
    async def delete_chat_session(session_id: str, request: Request):
        """删除对话会话及其所有消息"""
        try:
            db = get_chat_db()
            success = db.delete_session(session_id, _current_user(request)["id"])
            if not success:
                raise HTTPException(status_code=404, detail="Session not found")
            return JSONResponse({"message": "Session deleted successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error deleting chat session: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting chat session: {str(e)}")

    @api.get("/chat/sessions/{session_id}/messages")
    async def get_session_messages(
        session_id: str, request: Request, limit: Optional[int] = None
    ):
        """获取会话的所有消息"""
        try:
            db = get_chat_db()
            user_id = _current_user(request)["id"]
            if not db.get_session(session_id, user_id):
                raise HTTPException(status_code=404, detail="Session not found")
            messages = db.get_session_messages(session_id, user_id, limit)
            for message in messages:
                if message.get("role") == "assistant":
                    message["content"] = _strip_model_thinking(
                        message.get("content")
                    )
                message["prompt"] = _strip_thinking_from_messages(
                    message.get("prompt")
                )
            return JSONResponse({"messages": messages})
        except Exception as e:
            logger.error(f"Error getting session messages: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting session messages: {str(e)}")

    @api.post("/chat/sessions/{session_id}/messages")
    async def add_session_message(session_id: str, request: Request):
        """添加消息到会话"""
        try:
            data = await request.json()
            message_id = data.get("message_id", str(uuid.uuid4()))
            role = data.get("role")
            content = data.get("content")
            file_paths = data.get("file_paths")
            is_analysis = data.get("is_analysis", False)
            analysis_type = data.get("analysis_type")
            context_data = data.get("context")
            prompt_data = data.get("prompt")

            if not role or not content:
                raise HTTPException(status_code=400, detail="role and content are required")
            if role == "assistant":
                content = _strip_model_thinking(content)
                prompt_data = _strip_thinking_from_messages(prompt_data)
                if not content:
                    raise HTTPException(
                        status_code=400,
                        detail="assistant content is empty after removing model thinking",
                    )

            user = _current_user(request)
            db = get_chat_db()
            message = db.add_message(
                message_id=message_id,
                session_id=session_id,
                user_id=user["id"],
                role=role,
                content=content,
                file_paths=file_paths,
                is_analysis=is_analysis,
                analysis_type=analysis_type,
                context_data=context_data,
                prompt_data=prompt_data
            )
            if role in {"user", "assistant"}:
                activity_content = {"text": content}
                if file_paths:
                    activity_content["file_paths"] = file_paths
                if analysis_type:
                    activity_content["analysis_type"] = analysis_type
                _record_user_activity(
                    user,
                    "question" if role == "user" else "answer",
                    target_type="chat_session",
                    target_id=session_id,
                    content=activity_content,
                )
            return JSONResponse({"message": message})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error adding session message: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error adding session message: {str(e)}")

    @api.get("/chat/sessions/{session_id}/messages/recent")
    async def get_recent_messages(
        session_id: str, request: Request, limit: int = 10
    ):
        """获取最近的 N 条消息（用于上下文记忆）"""
        try:
            db = get_chat_db()
            user_id = _current_user(request)["id"]
            if not db.get_session(session_id, user_id):
                raise HTTPException(status_code=404, detail="Session not found")
            messages = db.get_recent_messages(session_id, user_id, limit)
            for message in messages:
                if message.get("role") == "assistant":
                    message["content"] = _strip_model_thinking(
                        message.get("content")
                    )
                message["prompt"] = _strip_thinking_from_messages(
                    message.get("prompt")
                )
            return JSONResponse({"messages": messages})
        except Exception as e:
            logger.error(f"Error getting recent messages: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting recent messages: {str(e)}")

    @api.delete("/chat/sessions/{session_id}/messages/{message_id}")
    async def delete_session_message(
        session_id: str, message_id: str, request: Request
    ):
        """删除单条消息"""
        try:
            db = get_chat_db()
            success = db.delete_message(
                message_id, session_id, _current_user(request)["id"]
            )
            if not success:
                raise HTTPException(status_code=404, detail="Message not found")
            return JSONResponse({"message": "Message deleted successfully"})
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error deleting message: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error deleting message: {str(e)}")

    # ========== Virtual Material Directory API ==========

    @api.get("/virtual-material-directory")
    async def get_virtual_material_directory():
        """Build the indicator-based virtual directory used by the material browser."""
        try:
            import pandas as pd

            input_root = Path(kng_instance.input_dir)
            root = {"key": "root", "children": [], "files": []}
            node_cache: dict[tuple[str, str, str], dict] = {}
            processed_index_paths: set[str] = set()
            try:
                processed_docs = (
                    await kng_instance.rag.lightrag.doc_status.get_docs_by_status(
                        DocStatus.PROCESSED
                    )
                )
                processed_index_paths = {
                    _normalize_index_file_path(doc.file_path)
                    for doc in processed_docs.values()
                    if getattr(doc, "file_path", None)
                }
            except Exception as error:
                logger.warning(
                    "Failed to load processed paths for virtual directory: %s",
                    error,
                )

            def cell_text(row, column: str, fallback: str = "") -> str:
                value = row.get(column, fallback)
                if value is None or pd.isna(value):
                    return fallback
                return str(value).strip() or fallback

            def add_node(parent: dict, node_type: str, name: str, title: str) -> dict:
                cache_key = (parent["key"], node_type, name)
                node = node_cache.get(cache_key)
                if node is None:
                    node = {
                        "key": f"{parent['key']}/{node_type}:{name}",
                        "title": title,
                        "children": [],
                        "files": [],
                    }
                    parent["children"].append(node)
                    node_cache[cache_key] = node
                return node

            def append_files(nodes: list[dict], files: list[dict]) -> None:
                for node in nodes:
                    existing_file_keys = {
                        item.get("logical_file_key", item["path"])
                        for item in node["files"]
                    }
                    for file_info in files:
                        file_key = file_info.get("logical_file_key", file_info["path"])
                        if file_key not in existing_file_keys:
                            node["files"].append(file_info)
                            existing_file_keys.add(file_key)

            for excel_file in kng_instance.get_evaluation_point_excel_files():
                school_dir = excel_file.parent
                try:
                    dataframe = pd.read_excel(excel_file)
                except Exception as error:
                    logger.warning(f"Failed to read virtual-directory Excel file {excel_file}: {error}")
                    continue

                files_by_name: dict[str, dict] = {}
                file_selection_ranks: dict[str, tuple[int, str]] = {}
                file_indicator_codes: dict[
                    str, set[tuple[int, int, int, int]]
                ] = {}
                try:
                    for material_file in school_dir.rglob("*"):
                        if not material_file.is_file() or material_file == excel_file:
                            continue
                        stat = material_file.stat()
                        relative_path = material_file.relative_to(input_root).as_posix()
                        file_info = {
                            "name": material_file.name,
                            "path": f"/{relative_path}",
                            "logical_file_key": f"{school_dir.name}/{material_file.name}",
                            "is_dir": False,
                            "files_count": 0,
                            "last_modified_timestamp": stat.st_mtime,
                            "size": stat.st_size,
                            "doc_status": None,
                        }
                        # The same logical file may be copied into several
                        # indicator directories. Prefer the physical copy that
                        # is actually present in doc_status; otherwise select
                        # deterministically instead of relying on filesystem
                        # traversal order, which differs across operating systems.
                        logical_name = canonical_material_filename(material_file.name)
                        normalized_relative_path = _normalize_index_file_path(
                            relative_path
                        )
                        selection_rank = (
                            0
                            if normalized_relative_path in processed_index_paths
                            else 1,
                            normalized_relative_path.casefold(),
                        )
                        if selection_rank < file_selection_ranks.get(
                            logical_name, (2, "")
                        ):
                            files_by_name[logical_name] = file_info
                            file_selection_ranks[logical_name] = selection_rank
                        for directory_name in material_file.relative_to(school_dir).parts[:-1]:
                            code_match = _INDICATOR_DIRECTORY_PATTERN.match(directory_name)
                            if code_match:
                                file_indicator_codes.setdefault(logical_name, set()).add(
                                    tuple(map(int, code_match.groups()))
                                )
                except OSError as error:
                    logger.warning(f"Failed to read material files from {school_dir}: {error}")

                year_match = re.search(r"20\d{2}", school_dir.name)
                year_name = year_match.group(0) if year_match else "未标注年份"
                first_codes, second_codes, third_codes = _infer_indicator_code_maps(
                    dataframe.to_dict("records"), file_indicator_codes
                )

                for _, row in dataframe.iterrows():
                    region_name = cell_text(row, "省份", "未标注地区")
                    school_name = cell_text(row, "中方合作机构", school_dir.name)
                    first_name = cell_text(row, "一级指标")
                    second_name = cell_text(row, "二级指标")
                    third_name = cell_text(row, "三级指标")
                    file_name = cell_text(row, "文件名")
                    if not (first_name and second_name and third_name and file_name):
                        continue

                    year_node = add_node(root, "year", year_name, year_name)
                    region_node = add_node(year_node, "region", region_name, region_name)
                    # Use the physical school directory as identity so two uploads
                    # with the same display name never share the wrong report folder.
                    school_node = add_node(region_node, "school", school_dir.name, school_name)
                    school_path = f"/{school_dir.relative_to(input_root).as_posix()}"
                    school_node["school_path"] = school_path

                    first_node = node_cache.get((school_node["key"], "first", first_name))
                    if first_node is None:
                        first_code = first_codes.get(
                            first_name, str(len(school_node["children"]) + 1)
                        )
                        first_node = add_node(
                            school_node, "first", first_name, f"{first_code}. {first_name}"
                        )
                        first_node["indicator_code"] = first_code
                    first_node["school_path"] = school_path

                    second_node = node_cache.get((first_node["key"], "second", second_name))
                    if second_node is None:
                        second_code = second_codes.get(
                            (first_name, second_name),
                            f"{first_node['indicator_code']}.{len(first_node['children']) + 1}",
                        )
                        second_node = add_node(
                            first_node, "second", second_name, f"{second_code} {second_name}"
                        )
                        second_node["indicator_code"] = second_code
                    second_node["school_path"] = school_path

                    third_node = node_cache.get((second_node["key"], "third", third_name))
                    if third_node is None:
                        third_code = third_codes.get(
                            (first_name, second_name, third_name),
                            f"{second_node['indicator_code']}.{len(second_node['children']) + 1}",
                        )
                        third_node = add_node(
                            second_node, "third", third_name, f"{third_code} {third_name}"
                        )
                        third_node["indicator_code"] = third_code
                    third_node["school_path"] = school_path

                    append_files(
                        [year_node, region_node, school_node, first_node, second_node, third_node],
                        [files_by_name[canonical_material_filename(file_name)]]
                        if canonical_material_filename(file_name) in files_by_name
                        else [],
                    )

            return JSONResponse({"tree": root["children"]})
        except Exception as error:
            logger.error(f"Error building virtual material directory: {error}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=str(error))

    # ========== Evaluation Points API ==========

    @api.get("/evaluation-points")
    async def get_evaluation_points():
        """从 Excel 表格中读取每个文件对应的评估点，支持多个学校目录"""
        try:
            import pandas as pd

            # 合并所有学校的评估点映射
            file_points = {}

            # 与问答过滤共用同一套 Excel 定位逻辑。
            for excel_file in kng_instance.get_evaluation_point_excel_files():
                try:
                    df = pd.read_excel(excel_file)
                except Exception as e:
                    logger.warning(f"Failed to read Excel file {excel_file}: {e}")
                    continue

                actual_names_by_key: dict[str, set[str]] = {}
                try:
                    for material_file in excel_file.parent.rglob("*"):
                        if not material_file.is_file() or material_file == excel_file:
                            continue
                        key = canonical_material_filename(material_file.name)
                        actual_names_by_key.setdefault(key, set()).add(material_file.name)
                except OSError as error:
                    logger.warning(
                        f"Failed to enumerate material files for {excel_file}: {error}"
                    )
                
                # 构建文件名到评估点的映射
                for _, row in df.iterrows():
                    file_name = row.get('文件名', '')
                    if file_name is None or pd.isna(file_name):
                        continue
                    file_name = str(file_name).strip()
                    if not file_name:
                        continue
                    
                    # 收集所有评估点（评估点1-9）
                    points = []
                    for i in range(1, 10):
                        point = row.get(f'评估点{i}')
                        if point and pd.notna(point):
                            points.append(str(point))
                    
                    if points:
                        matching_names = actual_names_by_key.get(
                            canonical_material_filename(file_name),
                            {file_name},
                        )
                        for matching_name in matching_names:
                            # 如果文件名已存在，合并评估点（去重）
                            if matching_name in file_points:
                                existing = set(file_points[matching_name])
                                existing.update(points)
                                file_points[matching_name] = list(existing)
                            else:
                                file_points[matching_name] = points
            
            return JSONResponse({"file_points": file_points})
        except Exception as e:
            logger.error(f"Error getting evaluation points: {str(e)}")
            logger.error(traceback.format_exc())
            raise HTTPException(status_code=500, detail=f"Error getting evaluation points: {str(e)}")

    return api, scan_manager

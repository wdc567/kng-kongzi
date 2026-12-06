#!/usr/bin/env python
"""
Standalone scanning script that runs kng scanning in a separate process.
Communicates progress back to the parent process via HTTP callback.

Usage:
    python kng_scan.py <input_dir> --data-dir <data_dir> --api-key <key> [--is-force]

Progress output format (HTTP callback):
    POST {callback_url}/{session_id} with {"type": "progress", "data": {...}}
    POST {callback_url}/{session_id} with {"type": "complete", "data": {...}}
    POST {callback_url}/{session_id} with {"type": "error", "data": {...}}
"""

import argparse
import asyncio
import atexit
from dataclasses import replace
import json
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path
import httpx
from query_rewrite import rewrite_query_with_route
from retrieval_utils import (
    attach_chunk_references,
    normalize_chunk_content,
    select_exact_chunks,
)
from bm25_index import rebuild_bm25_index, search_bm25_chunks

# Track completion temp dirs for cleanup in atexit (before _kill_process_group)
_completion_temp_dirs: list[str] = []


def _parse_completion_expanded_queries(
    raw_response, original_question: str, max_queries: int = 5
) -> list[str]:
    """Parse temporary-file query expansion output and retain the original query."""
    original = original_question.strip()
    if not original:
        return []
    queries = [original]
    if not isinstance(raw_response, str) or not raw_response.strip():
        return queries

    candidate_text = raw_response.strip()
    if candidate_text.startswith("```"):
        candidate_text = re.sub(
            r"^```(?:json)?\s*", "", candidate_text, flags=re.IGNORECASE
        )
        candidate_text = re.sub(r"\s*```$", "", candidate_text)
    try:
        parsed = json.loads(candidate_text)
    except json.JSONDecodeError:
        return queries

    candidates = parsed.get("queries", []) if isinstance(parsed, dict) else parsed
    if not isinstance(candidates, list):
        return queries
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


def _fuse_completion_chunks(
    query_results: list,
    limit: int,
    baseline_limit: int | None = None,
    route_weights: list[float] | tuple[float, ...] | None = None,
    preserve_baseline: bool = True,
) -> list[dict]:
    """Preserve original-query chunks, then append fused expansion results."""
    fused: dict[str, dict] = {}
    order = 0
    for route_index, result in enumerate(query_results):
        if isinstance(result, BaseException) or not isinstance(result, dict):
            continue
        route_weight = (
            max(0.0, float(route_weights[route_index]))
            if route_weights is not None and route_index < len(route_weights)
            else 1.0
        )
        chunks = result.get("data", {}).get("chunks", [])
        for rank, chunk in enumerate(chunks):
            if not isinstance(chunk, dict):
                continue
            chunk_key = normalize_chunk_content(chunk.get("content")) or str(
                chunk.get("chunk_id") or chunk.get("_id") or chunk.get("id") or ""
            )
            if chunk_key not in fused:
                fused[chunk_key] = {
                    "item": dict(chunk),
                    "score": 0.0,
                    "order": order,
                }
                order += 1
            fused[chunk_key]["score"] += route_weight / (60 + rank + 1)
    ranked = sorted(
        fused.values(),
        key=lambda entry: (-entry["score"], entry["order"]),
    )
    baseline_chunks = []
    if query_results and isinstance(query_results[0], dict):
        baseline_chunks = query_results[0].get("data", {}).get("chunks", [])
    baseline_limit = max(1, baseline_limit or limit)
    selected: list[dict] = []
    seen: set[str] = set()
    candidates = [entry["item"] for entry in ranked]
    if preserve_baseline:
        candidates = [*baseline_chunks[:baseline_limit], *candidates]
    for chunk in candidates:
        if not isinstance(chunk, dict):
            continue
        chunk_key = normalize_chunk_content(chunk.get("content")) or str(
            chunk.get("chunk_id") or chunk.get("_id") or chunk.get("id") or ""
        )
        if not chunk_key or chunk_key in seen:
            continue
        seen.add(chunk_key)
        selected.append(chunk)
        if len(selected) >= max(1, limit):
            break
    return selected


def _find_exact_completion_chunks(
    chunks: list[dict], phrase: str, limit: int
) -> list[dict]:
    """Return temporary-file chunks meeting the precise-match threshold."""
    return select_exact_chunks(chunks, phrase, limit)


def _cleanup_completion_temp_dirs():
    """Synchronously clean up completion temp dirs before process group kill."""
    import shutil as _shutil
    for d in _completion_temp_dirs[:]:
        try:
            _shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass
    _completion_temp_dirs.clear()


def _kill_process_group():
    """Kill entire process group on exit"""
    _cleanup_completion_temp_dirs()
    if sys.platform == 'win32':
        # The server owns the Windows scan process group and terminates it from
        # ScanProcessManager.cancel_scan(). Generating CTRL events from this
        # process's atexit handler can signal the scanner itself recursively
        # (SIGINT -> sys.exit -> atexit again), which makes normal completion
        # and Ctrl+C hang. There is nothing to clean up here after a normal
        # scan because parser subprocesses have already been awaited.
        return
    else:
        try:
            os.killpg(os.getpgid(os.getpid()), signal.SIGKILL)
        except Exception:
            pass

def _exit_on_stdin_close():
    """Exit when parent closes stdin pipe"""
    sys.stdin.read()
    _cleanup_completion_temp_dirs()
    _kill_process_group()
    os._exit(0)

# Process-lifecycle hooks are only needed when this file is executed as the
# scanner subprocess. Keeping imports side-effect free also makes retrieval
# helpers safe to exercise in unit tests.
if __name__ == "__main__":
    atexit.register(_kill_process_group)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda s, f: sys.exit(0))
    if os.environ.get("KNG_SCAN_SUBPROCESS") != "1":
        threading.Thread(target=_exit_on_stdin_close, daemon=True).start()

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

from kng import kng, FileProgress, ScanProgress, configure_logging
from lightrag.utils import logger


class ProcessProgressTracker:
    """Track and report progress via HTTP callback"""

    def __init__(self, callback_url: str = None, session_id: str = None):
        self.callback_url = callback_url
        self.session_id = session_id
        self.last_progress_hash = None
        self.http_client = None
        # Accumulate file progress across all callback invocations
        self.file_progress_accumulator: dict[str, FileProgress] = {}

    async def _get_http_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client"""
        if self.http_client is None:
            self.http_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        return self.http_client

    async def _send_callback(self, callback_type: str, data: dict):
        """Send progress update via HTTP callback"""
        if not self.callback_url:
            logger.error("No callback URL configured, skipping progress update")
            return

        try:
            client = await self._get_http_client()
            payload = {
                "type": callback_type,
                "data": data
            }
            callback_url_with_session = f"{self.callback_url}/{self.session_id}"
            logger.info(f"Sending callback to: {callback_url_with_session}, type: {callback_type}, data keys: {list(data.keys())[:5]}...")
            response = await client.post(callback_url_with_session, json=payload)
            response.raise_for_status()
            logger.info(f"Callback sent successfully: {callback_type}, status: {response.status_code}")
        except httpx.HTTPError as e:
            logger.error(f"Failed to send callback (HTTP error): {e}, response: {getattr(e, 'response', None)}")
        except Exception as e:
            logger.error(f"Failed to send callback (error): {e}")
            import traceback
            logger.error(traceback.format_exc())

    async def _send_progress(self, progress_data: dict):
        """Send progress update via HTTP callback"""
        await self._send_callback("progress", progress_data)

    async def _send_complete(self, result_data: dict):
        """Send completion message via HTTP callback"""
        await self._send_callback("complete", result_data)

    async def _send_error(self, error_data: dict):
        """Send error message via HTTP callback"""
        await self._send_callback("error", error_data)

    async def close(self):
        """Close HTTP client"""
        if self.http_client:
            await self.http_client.aclose()
            self.http_client = None

    def create_progress_callback(self, input_dir: str, kng_instance: kng = None):
        """Create a progress callback that reports to parent process via HTTP"""
        input_dir_path = Path(input_dir)

        # Return the wrapper callback that will be set as _external_progress_callback in kng.py
        return self._progress_callback_wrapper(input_dir_path, kng_instance)

    def _progress_callback_wrapper(self, input_dir_path: Path, kng_instance: kng = None):
        """Wrapper for progress callback that sends data via HTTP"""
        # Initialize last counts from kng_instance if available (for resume scan)
        # This ensures already-processed files are not lost when resuming a scan
        initial_processed = 0
        initial_failed = 0
        if kng_instance and hasattr(kng_instance, 'scan_progress'):
            initial_processed = kng_instance.scan_progress.processed_files
            initial_failed = kng_instance.scan_progress.failed_files

            # Copy existing file progress from kng_instance
            # This preserves progress from already-processed files
            if hasattr(kng_instance.scan_progress, 'file_progress') and kng_instance.scan_progress.file_progress:
                for file_path, file_prog in kng_instance.scan_progress.file_progress.items():
                    # Mark already-processed files as completed
                    file_progress_obj = FileProgress()
                    file_progress_obj.stage = "completed"
                    file_progress_obj.progress = 100
                    self.file_progress_accumulator[file_path] = file_progress_obj

        # Track last processed count to detect completed files
        last_processed_count = initial_processed
        # Track last failed count to detect failed files
        last_failed_count = initial_failed
        # Track last current file to detect when a file is completed
        last_current_file = None

        async def progress_callback(scan_progress):
            """Callback to report scan progress to parent process via HTTP

            Args:
                scan_progress: ScanProgress object containing all progress data
            """
            nonlocal last_processed_count, last_failed_count, last_current_file

            # Detect completed files by checking processed_files count
            # When processed_files increases, the previous file(s) are completed successfully
            if scan_progress.processed_files > last_processed_count:
                if last_current_file:
                    # Replace with lightweight object to free memory (parsing_stages_history etc.)
                    slim = FileProgress()
                    slim.stage = "completed"
                    slim.progress = 100
                    self.file_progress_accumulator[last_current_file] = slim
                last_processed_count = scan_progress.processed_files

            # Detect failed files
            if scan_progress.failed_files > last_failed_count:
                if last_current_file:
                    slim = FileProgress()
                    slim.stage = "failed"
                    slim.progress = 0
                    self.file_progress_accumulator[last_current_file] = slim
                last_failed_count = scan_progress.failed_files

            # Update accumulated file progress for current file
            if scan_progress.current_file and scan_progress.current_file_stage:
                # Update in-progress file from scan_progress.file_progress dictionary
                if scan_progress.current_file in scan_progress.file_progress:
                    # Copy FileProgress from scan_progress to accumulator
                    source_fp = scan_progress.file_progress[scan_progress.current_file]
                    if scan_progress.current_file not in self.file_progress_accumulator:
                        self.file_progress_accumulator[scan_progress.current_file] = FileProgress()
                    target_fp = self.file_progress_accumulator[scan_progress.current_file]
                    # Copy all fields
                    target_fp.stage = source_fp.stage
                    target_fp.progress = source_fp.progress
                    target_fp.parsing_current = source_fp.parsing_current
                    target_fp.parsing_total = source_fp.parsing_total
                    target_fp.parsing_stage = source_fp.parsing_stage
                    target_fp.parsing_stage_progress = source_fp.parsing_stage_progress
                    target_fp.parsing_progress = source_fp.parsing_progress
                    target_fp.parsing_cumulative_progress = source_fp.parsing_cumulative_progress
                    target_fp.parsing_stages_history = source_fp.parsing_stages_history
                    target_fp.multimodal_total = source_fp.multimodal_total
                    target_fp.multimodal_completed = source_fp.multimodal_completed
                    target_fp.multimodal_progress = source_fp.multimodal_progress
                    target_fp.text_insert_total = source_fp.text_insert_total
                    target_fp.text_insert_processed = source_fp.text_insert_processed
                    target_fp.text_insert_progress = source_fp.text_insert_progress
                    target_fp.ee_total = source_fp.ee_total
                    target_fp.ee_processed = source_fp.ee_processed
                    target_fp.ee_started_chunks = source_fp.ee_started_chunks
                    target_fp.ee_progress = source_fp.ee_progress
                    target_fp.em_total = source_fp.em_total
                    target_fp.em_processed = source_fp.em_processed
                    target_fp.em_progress = source_fp.em_progress
                    target_fp.em_phase1_total = source_fp.em_phase1_total
                    target_fp.em_phase1_processed = source_fp.em_phase1_processed
                    target_fp.em_phase1_started = source_fp.em_phase1_started
                    target_fp.em_phase1_progress = source_fp.em_phase1_progress
                    target_fp.em_phase2_total = source_fp.em_phase2_total
                    target_fp.em_phase2_processed = source_fp.em_phase2_processed
                    target_fp.em_phase2_started = source_fp.em_phase2_started
                    target_fp.em_phase2_progress = source_fp.em_phase2_progress
                    target_fp.em_phase3_total = source_fp.em_phase3_total
                    target_fp.em_phase3_processed = source_fp.em_phase3_processed
                    target_fp.em_phase3_progress = source_fp.em_phase3_progress
                    target_fp.rm_total = source_fp.rm_total
                    target_fp.rm_processed = source_fp.rm_processed
                    target_fp.rm_progress = source_fp.rm_progress
                    target_fp.mm_ee_total = source_fp.mm_ee_total
                    target_fp.mm_ee_processed = source_fp.mm_ee_processed
                    target_fp.mm_ee_started_chunks = source_fp.mm_ee_started_chunks
                    target_fp.mm_ee_progress = source_fp.mm_ee_progress
                    target_fp.mm_em_total = source_fp.mm_em_total
                    target_fp.mm_em_processed = source_fp.mm_em_processed
                    target_fp.mm_em_progress = source_fp.mm_em_progress
                    target_fp.mm_em_phase1_total = source_fp.mm_em_phase1_total
                    target_fp.mm_em_phase1_processed = source_fp.mm_em_phase1_processed
                    target_fp.mm_em_phase1_started = source_fp.mm_em_phase1_started
                    target_fp.mm_em_phase1_progress = source_fp.mm_em_phase1_progress
                    target_fp.mm_em_phase2_total = source_fp.mm_em_phase2_total
                    target_fp.mm_em_phase2_processed = source_fp.mm_em_phase2_processed
                    target_fp.mm_em_phase2_started = source_fp.mm_em_phase2_started
                    target_fp.mm_em_phase2_progress = source_fp.mm_em_phase2_progress
                    target_fp.mm_em_phase3_total = source_fp.mm_em_phase3_total
                    target_fp.mm_em_phase3_processed = source_fp.mm_em_phase3_processed
                    target_fp.mm_em_phase3_progress = source_fp.mm_em_phase3_progress
                    target_fp.mm_rm_total = source_fp.mm_rm_total
                    target_fp.mm_rm_processed = source_fp.mm_rm_processed
                    target_fp.mm_rm_progress = source_fp.mm_rm_progress
                    target_fp.in_multimodal_extract = source_fp.in_multimodal_extract
                    target_fp.llm_calls_started = source_fp.llm_calls_started
                    target_fp.llm_calls_completed = source_fp.llm_calls_completed
                    target_fp.embed_calls_started = source_fp.embed_calls_started
                    target_fp.embed_calls_completed = source_fp.embed_calls_completed
                    target_fp.error = source_fp.error

                # Track last current file
                last_current_file = scan_progress.current_file

            # Get current file's FileProgress for detailed progress
            current_file_progress = self.file_progress_accumulator.get(scan_progress.current_file) if scan_progress.current_file else None

            # Build progress data from scan_progress object
            progress_data = {
                "total_files": scan_progress.total_files,
                "processed_files": scan_progress.processed_files,
                "failed_files": scan_progress.failed_files,
                "current_file": scan_progress.current_file or "",
                "current_file_stage": scan_progress.current_file_stage or "",
                "current_file_stage_progress": scan_progress.current_file_stage_progress,
                "overall_progress": scan_progress.overall_progress,
                # Convert FileProgress objects to dicts for JSON serialization
                "file_progress": {
                    path: {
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
                    for path, fp in self.file_progress_accumulator.items()
                },
            }

            # Send progress via HTTP callback
            await self._send_progress(progress_data)
            logger.debug(f"Progress callback sent: {scan_progress.processed_files}/{scan_progress.total_files}, stage={scan_progress.current_file_stage}, overall={scan_progress.overall_progress:.1f}%")

        return progress_callback

    async def send_initialization_complete(self):
        """Send initialization complete message"""
        await self._send_progress({"status": "initialization_complete"})

    async def send_scan_complete(self, duration: float, processed_files: int, failed_files: int, kng_instance: kng = None):
        """Send scan complete message"""
        # Include final progress data if kng_instance is available
        complete_data = {
            "duration": duration,
            "processed_files": processed_files,
            "failed_files": failed_files,
            "status": "success"
        }

        # Add final progress from kng_instance if available
        if kng_instance and hasattr(kng_instance, 'scan_progress'):
            progress = kng_instance.scan_progress
            complete_data["total_files"] = progress.total_files
            complete_data["processed_files"] = progress.processed_files
            complete_data["failed_files"] = progress.failed_files
            complete_data["current_file_stage"] = "completed"
            complete_data["current_file_stage_progress"] = 100.0
            complete_data["overall_progress"] = 100.0
            # Include accumulated file progress (convert FileProgress objects to dicts)
            complete_data["file_progress"] = {
                path: {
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
                for path, fp in self.file_progress_accumulator.items()
            }

        await self._send_complete(complete_data)

    async def send_scan_error(self, error_message: str, error_type: str = "unknown"):
        """Send scan error message"""
        await self._send_error({
            "message": error_message,
            "type": error_type
        })



class CompletionProgressTracker:
    """Track and stream completion results via HTTP callback."""

    def __init__(self, callback_url: str = None, session_id: str = None):
        self.callback_url = callback_url
        self.session_id = session_id
        self.http_client = None

    async def _get_http_client(self) -> httpx.AsyncClient:
        if self.http_client is None:
            self.http_client = httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        return self.http_client

    async def _send_callback(self, callback_type: str, data: dict):
        if not self.callback_url or not self.session_id:
            logger.error("No callback URL/session configured, skipping callback")
            return
        try:
            client = await self._get_http_client()
            payload = {"type": callback_type, "data": data}
            url = f"{self.callback_url}/{self.session_id}"
            response = await client.post(url, json=payload)
            response.raise_for_status()
            logger.debug(f"Completion callback sent: {callback_type}")
        except Exception as e:
            logger.error(f"Failed to send completion callback: {e}")

    async def send_context(self, context_data: dict):
        """Send context (entities, chunks, etc.) as the first callback."""
        await self._send_callback("context", context_data)

    async def send_chunk(self, content: str):
        """Send a single LLM streaming chunk."""
        await self._send_callback("chunk", {"content": content})

    async def send_complete(self, full_content: str):
        """Send completion with full accumulated text."""
        await self._send_callback("complete", {"content": full_content})

    async def send_error(self, message: str):
        """Send error."""
        await self._send_callback("error", {"message": message})

    async def send_progress(self, progress_data: dict):
        """Send parsing progress update."""
        await self._send_callback("progress", progress_data)

    async def close(self):
        if self.http_client:
            await self.http_client.aclose()
            self.http_client = None


async def run_completion(
    input_dir: str = None,
    data_dir: str = None,
    api_key: str = None,
    base_url: str = None,
    llm_model_name: str = None,
    embed_model_name: str = None,
    question: str = None,
    system_prompt: str = None,
    stream: bool = True,
    callback_url: str = None,
    session_id: str = None,
    llm_base_url: str = None,
    embed_base_url: str = None,
    llm_api_key: str = None,
    embed_api_key: str = None,
    vlm_model_name: str = None,
    vlm_base_url: str = None,
    vlm_api_key: str = None,
    rerank_model_name: str = None,
    rerank_base_url: str = None,
    rerank_api_key: str = None,
    llm_max_tokens: int = 0,
    vlm_max_tokens: int = 0,
    embed_max_token_size: int = 8192,
    parser: str = None,
    mineru_api_url: str = None,
    docling_api_url: str = None,
    file_paths: list = None,
    enable_image: bool = True,
    enable_table: bool = True,
    enable_equation: bool = True,
    scan_callback_url: str = None,
    scan_session_id: str = None,
    top_k: int = None,
    response_type: str = None,
    user_prompt: str = None,
    retrieval_mode: str = "semantic",
):
    """Run a completion query against a knowledge base built from specified files.

    Two modes:
    - With file_paths: uses real input_dir and data_dir from the service. Creates a
      kng instance that loads existing data, then scans only the specified files
      (LightRAG deduplication skips already-processed files). Queries in naive mode.
    - Without file_paths: creates a temp data_dir, scans everything in input_dir,
      queries in naive mode. Used for uploaded-file scenarios where the server
      provides a temp input_dir.

    When scanning is needed, progress is reported via scan_callback_url so that
    SystemStatus can display the parsing progress. LLM response is streamed back
    via the completion callback_url.
    """
    tracker = CompletionProgressTracker(callback_url=callback_url, session_id=session_id)
    working_dir = None

    try:
        # --- 1. Validate input_dir ---
        if not input_dir:
            await tracker.send_error("No input directory provided")
            return

        input_path = Path(input_dir)
        logger.info(f"Completion: input_dir={input_dir}, exists={input_path.exists()}")
        if not input_path.exists():
            await tracker.send_error(f"Input directory does not exist: {input_dir}")
            return

        # When file_paths are specified, verify they exist in input_dir
        if file_paths:
            input_dir_path = input_path.resolve()
            missing = []
            for fp in file_paths:
                resolved = (input_dir_path / fp.lstrip('/')).resolve()
                if not resolved.exists():
                    missing.append(fp)
            if missing:
                logger.warning(f"Completion: missing files: {missing}")

        # Without file_paths, verify input_dir is not empty
        if not file_paths and not any(input_path.iterdir()):
            await tracker.send_error("No files found in input directory")
            return

        # --- 2. Determine data_dir for kng storage ---
        import tempfile
        if data_dir:
            working_dir = data_dir
            os.makedirs(working_dir, exist_ok=True)
        else:
            working_dir = tempfile.mkdtemp(prefix="kng_completion_")
            _completion_temp_dirs.append(working_dir)

        # --- 3. Create temporary kng instance ---
        actual_llm_api_key = llm_api_key or api_key
        actual_embed_api_key = embed_api_key or api_key
        actual_vlm_api_key = vlm_api_key or api_key
        actual_rerank_api_key = rerank_api_key or api_key
        actual_llm_base_url = llm_base_url or base_url
        actual_embed_base_url = embed_base_url or base_url
        actual_vlm_base_url = vlm_base_url or base_url
        actual_rerank_base_url = rerank_base_url or base_url

        def llm_model_func():
            return {
                'model': llm_model_name,
                'api_key': actual_llm_api_key,
                'base_url': actual_llm_base_url,
                'max_tokens': llm_max_tokens or None,
            }

        def vision_model_func():
            return {
                'model': vlm_model_name,
                'api_key': actual_vlm_api_key,
                'base_url': actual_vlm_base_url,
                'max_tokens': vlm_max_tokens or None,
            }

        def embedding_func():
            return {
                'model': embed_model_name,
                'api_key': actual_embed_api_key,
                'base_url': actual_embed_base_url,
                'max_token_size': embed_max_token_size or 8192,
            }

        def rerank_func():
            return {
                'model': rerank_model_name,
                'api_key': actual_rerank_api_key,
                'base_url': actual_rerank_base_url,
            }

        temp_kng = kng(
            input_dir=input_dir,
            data_dir=working_dir,
            llm_model_func=llm_model_func,
            vision_model_func=vision_model_func,
            embedding_func=embedding_func,
            rerank_func=rerank_func,
            enable_image=enable_image,
            enable_table=enable_table,
            enable_equation=enable_equation,
            parser=parser,
            mineru_api_url=mineru_api_url,
            docling_api_url=docling_api_url,
        )

        # --- 4. Initialize and scan ---
        await temp_kng.init()

        need_scan = True
        scan_progress_tracker = None

        # Set up scan progress reporting to SystemStatus via the scan callback endpoint
        if scan_callback_url and scan_session_id:
            scan_progress_tracker = ProcessProgressTracker(
                callback_url=scan_callback_url,
                session_id=scan_session_id,
            )

        # Build progress callback that forwards to both SystemStatus and completion SSE stream
        original_scan_callback = None
        if scan_progress_tracker:
            original_scan_callback = scan_progress_tracker.create_progress_callback(input_dir, temp_kng)

        async def combined_progress_callback(scan_progress):
            """Forward scan progress to both SystemStatus tracker and completion SSE stream."""
            # Forward to SystemStatus (scan callback endpoint)
            if original_scan_callback:
                await original_scan_callback(scan_progress)
            # Forward to completion SSE stream (so ChatPane shows parsing progress)
            progress_info = {}
            if scan_progress.current_file:
                progress_info["current_file"] = scan_progress.current_file
            if scan_progress.current_file_stage:
                progress_info["current_file_stage"] = scan_progress.current_file_stage
            if scan_progress.overall_progress is not None:
                progress_info["overall_progress"] = scan_progress.overall_progress
            if scan_progress.total_files is not None:
                progress_info["total_files"] = scan_progress.total_files
            if scan_progress.processed_files is not None:
                progress_info["processed_files"] = scan_progress.processed_files
            if scan_progress.failed_files is not None:
                progress_info["failed_files"] = scan_progress.failed_files
            if scan_progress.current_file_stage_progress is not None:
                progress_info["current_file_stage_progress"] = scan_progress.current_file_stage_progress
            if progress_info:
                await tracker.send_progress(progress_info)

        scan_progress_callback = combined_progress_callback if original_scan_callback else None

        # For upload mode (no scan_callback_url), still send progress to completion stream
        if not scan_progress_callback:
            async def completion_only_progress_callback(scan_progress):
                progress_info = {}
                if scan_progress.current_file:
                    progress_info["current_file"] = scan_progress.current_file
                if scan_progress.current_file_stage:
                    progress_info["current_file_stage"] = scan_progress.current_file_stage
                if scan_progress.overall_progress is not None:
                    progress_info["overall_progress"] = scan_progress.overall_progress
                if scan_progress.total_files is not None:
                    progress_info["total_files"] = scan_progress.total_files
                if scan_progress.processed_files is not None:
                    progress_info["processed_files"] = scan_progress.processed_files
                if scan_progress.failed_files is not None:
                    progress_info["failed_files"] = scan_progress.failed_files
                if scan_progress.current_file_stage_progress is not None:
                    progress_info["current_file_stage_progress"] = scan_progress.current_file_stage_progress
                if progress_info:
                    await tracker.send_progress(progress_info)
            scan_progress_callback = completion_only_progress_callback

        if file_paths:
            # file_paths mode: using real data_dir with existing data.
            # Check which files are already fully processed to avoid redundant scanning.
            unprocessed_files = []
            for fp in file_paths:
                # doc_status stores paths relative to input_dir without leading slash
                lookup_path = fp.lstrip('/')
                doc = await temp_kng.rag.lightrag.doc_status.get_doc_by_file_path(lookup_path)
                if doc and doc.get("status") == "processed":
                    logger.info(f"Completion: file already processed, skipping: {fp}")
                else:
                    unprocessed_files.append(fp)

            if unprocessed_files:
                # Some files not yet processed — scan only those
                temp_completion_input = tempfile.mkdtemp(prefix="kng_completion_input_")
                _completion_temp_dirs.append(temp_completion_input)
                input_dir_path = Path(input_dir).resolve()
                for fp in unprocessed_files:
                    src = input_dir_path / fp.lstrip('/')
                    if src.exists():
                        dst = Path(temp_completion_input) / fp.lstrip('/')
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        os.symlink(str(src), str(dst))
                temp_kng.input_dir = temp_completion_input
                logger.info(f"Completion: scanning {len(unprocessed_files)}/{len(file_paths)} unprocessed files")
                await temp_kng.scan(sync=True, is_force=False, progress_callback=scan_progress_callback)
            else:
                # All files already processed — skip scan entirely
                logger.info(f"Completion: all {len(file_paths)} files already processed, skipping scan")
                need_scan = False
                # Notify server that scan phase is complete (no work was needed)
                if scan_progress_tracker:
                    await scan_progress_tracker._send_progress({
                        "scanning": False,
                        "overall_progress": 100.0,
                        "total_files": len(file_paths),
                        "processed_files": len(file_paths),
                        "failed_files": 0,
                        "current_file": "",
                        "current_file_stage": "completed",
                        "current_file_stage_progress": 100.0,
                    })
                    await scan_progress_tracker._send_complete({
                        "overall_progress": 100.0,
                        "total_files": len(file_paths),
                        "processed_files": len(file_paths),
                        "failed_files": 0,
                    })
        else:
            # Uploaded files mode: temp dirs, chunk-only scan
            temp_kng.rag.lightrag.skip_entity_extraction = True
            temp_kng._last_scan_config = {"skip_entity_extraction": True}
            logger.info(f"Completion: starting chunk-only scan of {input_dir}")
            await temp_kng.scan(sync=True, is_force=True, progress_callback=scan_progress_callback)

        if need_scan:
            logger.info("Completion: scan finished, starting query")
        else:
            logger.info("Completion: starting query (no scan needed)")

        # --- 5. Query the temporary knowledge base ---
        from lightrag import QueryParam
        retrieval_mode = str(retrieval_mode or "semantic").lower()
        if retrieval_mode not in {"semantic", "exact", "expanded"}:
            retrieval_mode = "semantic"
        qp_kwargs = dict(
            mode="naive",
            stream=True,
            knowledge_source="kg",
        )
        if top_k is not None:
            qp_kwargs["top_k"] = top_k
        if response_type is not None:
            qp_kwargs["response_type"] = response_type
        if user_prompt is not None:
            qp_kwargs["user_prompt"] = user_prompt
        qp_kwargs["excluded_file_paths"] = temp_kng.get_ignored_xlsx_file_paths()
        query_param = QueryParam(**qp_kwargs)

        async def send_direct_chunk_answer(answer_prompt: str, chunks: list[dict]):
            if chunks:
                references, chunks = attach_chunk_references(chunks)
                await tracker.send_context(
                    {
                        "entities": [],
                        "relationships": [],
                        "chunks": chunks,
                        "references": references,
                    }
                )
            use_llm_func = (
                query_param.model_func
                or temp_kng.rag.lightrag.llm_model_func
            )
            response = await use_llm_func(
                answer_prompt,
                system_prompt=system_prompt,
                history_messages=[],
                stream=True,
                _priority=8,
            )
            full_content = ""
            if hasattr(response, "__aiter__"):
                async for chunk in response:
                    if chunk:
                        full_content += chunk
                        if stream:
                            await tracker.send_chunk(chunk)
            else:
                full_content = response if isinstance(response, str) else str(response)
            await tracker.send_complete(full_content)

        if retrieval_mode == "exact":
            exact_phrase = question.strip()
            try:
                exact_limit = max(
                    1,
                    min(
                        int(
                            top_k
                            or query_param.chunk_top_k
                            or query_param.top_k
                            or 10
                        ),
                        100,
                    ),
                )
            except (TypeError, ValueError):
                exact_limit = 10
            exact_candidate_limit = exact_limit * 4

            try:
                exact_candidates = await search_bm25_chunks(
                    temp_kng.rag.lightrag,
                    exact_phrase,
                    top_k=exact_candidate_limit,
                )
            except Exception as exc:
                logger.warning(
                    "Temporary exact retrieval BM25 candidate search failed: %s",
                    exc,
                )
                exact_candidates = []
            if not exact_candidates:
                try:
                    exact_candidates = await temp_kng.rag.lightrag.chunks_vdb.query(
                        exact_phrase,
                        top_k=exact_candidate_limit,
                    )
                except Exception as exc:
                    logger.warning(
                        "Temporary exact retrieval vector fallback failed: %s",
                        exc,
                    )
                    exact_candidates = []
            exact_chunks = _find_exact_completion_chunks(
                exact_candidates,
                exact_phrase,
                exact_limit,
            )

            if exact_chunks:
                exact_context = "\n\n".join(
                    f"[材料：{chunk.get('file_path', '')}]\n{chunk.get('content', '')}"
                    for chunk in exact_chunks
                )
                answer_prompt = f"""请仅依据下列与用户输入达到精准匹配阈值的临时文件片段回答。
候选片段可能因用户输入有少量错别字而不是逐字一致；不要使用仅语义相关但未达到精准匹配阈值的其他材料。如片段不足以回答，请明确说明。

用户检索内容：{exact_phrase}

材料片段：
{exact_context}

用户问题：{question}"""
            else:
                answer_prompt = f"""未在用户临时上传的文件中找到与以下内容达到精准匹配阈值的片段：{exact_phrase}
请直接告知用户未找到足够匹配的材料，不要改用相关检索。

用户问题：{question}"""
            await send_direct_chunk_answer(answer_prompt, exact_chunks)
            return

        rewrite_result = await rewrite_query_with_route(
            question,
            model_func=temp_kng.rag.lightrag.llm_model_func,
            retrieval_mode=retrieval_mode,
            conversation_history=None,
        )
        retrieval_query = rewrite_result.query
        need_graph = rewrite_result.need_graph and not bool(
            getattr(temp_kng.rag.lightrag, "skip_entity_extraction", False)
        )
        if retrieval_query != question.strip():
            query_param.original_query = question

        if retrieval_mode == "expanded":
            use_llm_func = (
                query_param.model_func
                or temp_kng.rag.lightrag.llm_model_func
            )
            expansion_prompt = f"""请为下面的问题生成用于临时文件检索的扩展查询。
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
                    _priority=8,
                )
                expanded_queries = _parse_completion_expanded_queries(
                    expansion_response,
                    retrieval_query,
                    max_queries=5,
                )
            except Exception as exc:
                logger.warning(
                    "Temporary expanded query generation failed; "
                    "falling back to the original query: %s",
                    exc,
                )
                expanded_queries = [retrieval_query]

            try:
                baseline_limit = max(1, min(int(top_k or 10), 100))
            except (TypeError, ValueError):
                baseline_limit = 10
            route_candidate_limit = min(baseline_limit * 4, 100)
            expanded_limit = min(baseline_limit * 2, 100)
            fusion_candidate_limit = min(route_candidate_limit * 2, 100)
            expanded_query_param = replace(
                query_param,
                enable_rerank=False,
                chunk_top_k=route_candidate_limit,
            )

            async def _retrieve_completion_bm25() -> dict:
                try:
                    chunks = await search_bm25_chunks(
                        temp_kng.rag.lightrag,
                        question,
                        top_k=route_candidate_limit,
                    )
                except Exception as exc:
                    logger.warning(
                        "Temporary expanded BM25 retrieval failed: %s", exc
                    )
                    chunks = []
                return {
                    "data": {
                        "entities": [],
                        "relationships": [],
                        "chunks": chunks,
                        "references": [],
                    }
                }

            recall_tasks = [
                    temp_kng.rag.lightrag.aquery_data(
                        expanded_query,
                        param=expanded_query_param,
                    )
                    for expanded_query in expanded_queries
                ]
            recall_tasks.append(_retrieve_completion_bm25())
            if need_graph:
                graph_query_param = replace(
                    query_param,
                    mode="hybrid",
                    knowledge_source="kg",
                    stream=False,
                    enable_rerank=False,
                    chunk_top_k=route_candidate_limit,
                )
                recall_tasks.append(
                    temp_kng.rag.lightrag.aquery_data(
                        retrieval_query,
                        param=graph_query_param,
                    )
                )
            query_results = await asyncio.gather(
                *recall_tasks,
                return_exceptions=True,
            )
            expanded_chunks = _fuse_completion_chunks(
                query_results,
                fusion_candidate_limit,
                baseline_limit=baseline_limit,
            )
            if expanded_chunks and query_param.enable_rerank:
                from lightrag.utils import apply_rerank_if_enabled

                fused_chunks_before_rerank = list(expanded_chunks)
                reranked_chunks = await apply_rerank_if_enabled(
                    question,
                    expanded_chunks,
                    {
                        "rerank_model_func": (
                            temp_kng.rag.lightrag.rerank_model_func
                        )
                    },
                    enable_rerank=True,
                    top_n=expanded_limit,
                )
                baseline_result = (
                    query_results[0]
                    if query_results and isinstance(query_results[0], dict)
                    else {"data": {"chunks": []}}
                )
                expanded_chunks = _fuse_completion_chunks(
                    [
                        {
                            "data": {
                                "chunks": [
                                    *reranked_chunks,
                                    *fused_chunks_before_rerank,
                                ]
                            }
                        },
                        baseline_result,
                    ],
                    expanded_limit,
                    baseline_limit=expanded_limit,
                )
            else:
                expanded_chunks = _fuse_completion_chunks(
                    [
                        query_results[0]
                        if query_results and isinstance(query_results[0], dict)
                        else {"data": {"chunks": []}},
                        {"data": {"chunks": expanded_chunks}},
                    ],
                    expanded_limit,
                    baseline_limit=baseline_limit,
                )
            expanded_context = "\n\n".join(
                f"[材料：{chunk.get('file_path', '')}]\n{chunk.get('content', '')}"
                for chunk in expanded_chunks
            )
            if expanded_context:
                answer_prompt = f"""请仅依据下列从用户临时上传文件中通过扩展检索命中的材料片段回答。
扩展查询只用于查找材料，不代表用户提出了新的问题。
如果材料不足以回答，请明确说明，不要编造。

材料片段：
{expanded_context}

用户原始问题：{question}"""
            else:
                answer_prompt = f"""在用户临时上传的文件中未检索到与问题相关的材料片段。
请直接说明未找到相关内容，不要使用文件之外的知识回答。

用户问题：{question}"""
            await send_direct_chunk_answer(answer_prompt, expanded_chunks)
            return

        if retrieval_mode == "semantic":
            try:
                semantic_limit = max(1, min(int(top_k or 10), 100))
            except (TypeError, ValueError):
                semantic_limit = 10
            route_candidate_limit = min(semantic_limit * 4, 100)
            vector_param = replace(
                query_param,
                enable_rerank=False,
                chunk_top_k=route_candidate_limit,
            )
            graph_param = replace(
                query_param,
                mode="hybrid",
                knowledge_source="kg",
                stream=False,
                enable_rerank=False,
                chunk_top_k=route_candidate_limit,
            )
            async def _retrieve_semantic_bm25() -> dict:
                try:
                    chunks = await search_bm25_chunks(
                        temp_kng.rag.lightrag,
                        retrieval_query,
                        top_k=route_candidate_limit,
                    )
                except Exception as exc:
                    logger.warning(
                        "Temporary semantic BM25 retrieval failed: %s", exc
                    )
                    chunks = []
                return {"data": {"chunks": chunks}}

            route_tasks = [
                temp_kng.rag.lightrag.aquery_data(
                    retrieval_query, param=vector_param
                ),
                _retrieve_semantic_bm25(),
            ]
            route_weights = [1.0, 1.0]
            if need_graph:
                route_tasks.append(
                    temp_kng.rag.lightrag.aquery_data(
                        retrieval_query, param=graph_param
                    )
                )
                route_weights.append(0.35)
            route_results = await asyncio.gather(
                *route_tasks, return_exceptions=True
            )
            related_chunks = _fuse_completion_chunks(
                route_results,
                route_candidate_limit,
                baseline_limit=semantic_limit,
                route_weights=route_weights,
                preserve_baseline=False,
            )
            if related_chunks and query_param.enable_rerank:
                from lightrag.utils import apply_rerank_if_enabled

                fused_chunks = list(related_chunks)
                reranked_chunks = await apply_rerank_if_enabled(
                    question,
                    related_chunks,
                    {
                        "rerank_model_func": (
                            temp_kng.rag.lightrag.rerank_model_func
                        )
                    },
                    enable_rerank=True,
                    top_n=semantic_limit,
                )
                related_chunks = _fuse_completion_chunks(
                    [
                        {"data": {"chunks": [*reranked_chunks, *fused_chunks]}},
                    ],
                    semantic_limit,
                    baseline_limit=semantic_limit,
                    preserve_baseline=False,
                )
            else:
                related_chunks = related_chunks[:semantic_limit]

            related_context = "\n\n".join(
                f"[材料：{chunk.get('file_path', '')}]\n{chunk.get('content', '')}"
                for chunk in related_chunks
            )
            if related_context:
                answer_prompt = f"""请仅依据下列通过向量和 BM25 关键词融合检索命中的原始材料片段回答。
图谱关系只用于补充查找原始材料，不得脱离材料作答；如果材料不足，请明确说明，不要编造。

材料片段：
{related_context}

用户原始问题：{question}"""
            else:
                answer_prompt = f"""知识库中没有检索到与问题相关的原始材料片段。
请直接说明未找到相关内容，不要使用材料之外的知识回答。

用户问题：{question}"""
            await send_direct_chunk_answer(answer_prompt, related_chunks)
            return

        result = await temp_kng.rag.lightrag.aquery_llm(
            retrieval_query, param=query_param, system_prompt=system_prompt
        )

        # --- 6. Send context ---
        raw_data = result.get("data", {})
        context_data = None
        if raw_data:
            ctx_entities = raw_data.get("entities", [])
            ctx_relationships = raw_data.get("relationships", [])
            ctx_chunks = raw_data.get("chunks", [])
            ctx_references = raw_data.get("references", [])
            if ctx_entities or ctx_relationships or ctx_chunks:
                context_data = {
                    "entities": ctx_entities,
                    "relationships": ctx_relationships,
                    "chunks": ctx_chunks,
                    "references": ctx_references,
                }
        if context_data:
            await tracker.send_context(context_data)

        # --- 7. Stream LLM response via callbacks ---
        llm_response = result.get("llm_response", {})
        full_content = ""

        if llm_response.get("is_streaming") and llm_response.get("response_iterator"):
            response_iterator = llm_response["response_iterator"]
            async for chunk in response_iterator:
                if chunk:
                    full_content += chunk
                    if stream:
                        await tracker.send_chunk(chunk)
        else:
            full_content = llm_response.get("content", "")

        # --- 8. Send complete ---
        await tracker.send_complete(full_content)

    except asyncio.CancelledError:
        await tracker.send_error("Completion was cancelled")
        raise
    except Exception as e:
        import traceback
        logger.error(f"Completion error: {e}")
        logger.error(traceback.format_exc())
        await tracker.send_error(str(e))
    finally:
        # Close HTTP clients
        await tracker.close()
        if scan_progress_tracker:
            await scan_progress_tracker.close()
        # Clean up any temp dirs we created (tracked in _completion_temp_dirs)
        # This includes: self-created working_dir, temp symlink input dirs
        import shutil
        for d in _completion_temp_dirs[:]:
            shutil.rmtree(d, ignore_errors=True)
        _completion_temp_dirs.clear()
        # Note: uploaded_dir and data_dir cleanup is handled by the server
        # (server owns temp_root and cleans it up via cleanup())


async def run_scan(
    input_dir: str,
    data_dir: str,
    api_key: str,
    base_url: str,
    llm_model_name: str,
    embed_model_name: str,
    vlm_model_name: str,
    llm_base_url: str = None,
    embed_base_url: str = None,
    vlm_base_url: str = None,
    llm_api_key: str = None,
    embed_api_key: str = None,
    vlm_api_key: str = None,
    rerank_model_name: str = None,
    rerank_base_url: str = None,
    rerank_api_key: str = None,
    is_force: bool = False,
    skip_entity_extraction: bool = False,
    callback_url: str = None,
    session_id: str = None,
    exclude_patterns: list = None,
    enable_image: bool = True,
    enable_table: bool = True,
    enable_equation: bool = True,
    parser: str = None,
    mineru_api_url: str = None,
    docling_api_url: str = None,
    llm_max_tokens: int = 0,
    vlm_max_tokens: int = 0,
    embed_max_token_size: int = 8192,
):
    """Run the scanning process and report progress via HTTP callback"""
    tracker = ProcessProgressTracker(callback_url=callback_url, session_id=session_id)

    try:
        # Create model parameter callbacks for dynamic retrieval
        # Use separate API keys and base URLs if provided, otherwise fall back to unified values
        actual_llm_api_key = llm_api_key or api_key
        actual_embed_api_key = embed_api_key or api_key
        actual_vlm_api_key = vlm_api_key or api_key
        actual_rerank_api_key = rerank_api_key or api_key

        actual_llm_base_url = llm_base_url or base_url
        actual_embed_base_url = embed_base_url or base_url
        actual_vlm_base_url = vlm_base_url or base_url
        actual_rerank_base_url = rerank_base_url or base_url

        def llm_model_func():
            return {
                'model': llm_model_name,
                'api_key': actual_llm_api_key,
                'base_url': actual_llm_base_url,
                'max_tokens': llm_max_tokens or None,
            }

        def vision_model_func():
            return {
                'model': vlm_model_name,
                'api_key': actual_vlm_api_key,
                'base_url': actual_vlm_base_url,
                'max_tokens': vlm_max_tokens or None,
            }

        def embedding_func():
            return {
                'model': embed_model_name,
                'api_key': actual_embed_api_key,
                'base_url': actual_embed_base_url,
                'max_token_size': embed_max_token_size or 8192,
            }

        def rerank_func():
            return {
                'model': rerank_model_name,
                'api_key': actual_rerank_api_key,
                'base_url': actual_rerank_base_url,
            }

        # Initialize kng instance
        kng_instance = kng(
            input_dir=input_dir,
            data_dir=data_dir,
            llm_model_func=llm_model_func,
            vision_model_func=vision_model_func,
            embedding_func=embedding_func,
            rerank_func=rerank_func,
            exclude_patterns=exclude_patterns,
            enable_image=enable_image,
            enable_table=enable_table,
            enable_equation=enable_equation,
            parser=parser,
            mineru_api_url=mineru_api_url,
            docling_api_url=docling_api_url,
        )

        # Set _last_scan_config so save_status() preserves the scan config
        # (kng_scan.py creates its own kng instance, bypassing start_scan()
        # which normally sets _last_scan_config)
        kng_instance._last_scan_config = {
            "enable_image": enable_image,
            "enable_table": enable_table,
            "enable_equation": enable_equation,
            "parser": parser,
            "mineru_api_url": mineru_api_url,
            "docling_api_url": docling_api_url,
            "skip_entity_extraction": skip_entity_extraction,
            "is_force": is_force,
        }

        # Initialize RAG
        await kng_instance.init()
        await tracker.send_initialization_complete()

        # If force scan, perform complete reset of RAG storage
        if is_force:
            import shutil

            logger.info("Force scan requested, resetting storage...")

            # Reset all LightRAG storage namespaces
            await kng_instance._reset_lightrag_storage()

            # Delete data directory (physical files)
            if os.path.exists(data_dir):
                logger.info(f"Deleting data directory for force scan: {data_dir}")
                shutil.rmtree(data_dir)
                logger.info(f"Successfully deleted data directory: {data_dir}")

            # Reset RAG instance
            kng_instance.rag = None

            # Re-initialize RAG with fresh storage
            await kng_instance.init()
            logger.info("RAG instance re-initialized with fresh storage")

        # Record start time
        start_time = time.time()

        try:
            # Create progress callback for HTTP reporting
            progress_callback = tracker.create_progress_callback(input_dir, kng_instance)
            
            # Run the scan with progress tracking using kng_instance.scan()
            # This calls the internal _run_scan_task which will invoke our external callback
            if skip_entity_extraction:
                kng_instance.rag.lightrag.skip_entity_extraction = True
                logger.info(f"[CHUNK-ONLY MODE] skip_entity_extraction set to True on lightrag instance")
            await kng_instance.scan(sync=True, is_force=False, progress_callback=progress_callback)
        except Exception as scan_error:
            logger.error(f"Scan error: {scan_error}")
            import traceback
            traceback.print_exc()
            raise

        # Record end time
        end_time = time.time()
        duration = end_time - start_time

        logger.info(f"Scan completed successfully: {kng_instance.scan_progress.processed_files} files processed, {kng_instance.scan_progress.failed_files} failed")

        # CRITICAL: Ensure all data is persisted to disk before sending completion
        # This fixes the issue where chunks are not available after scan completes
        # but are available after server restart
        logger.info("Persisting all data to disk before sending completion...")
        try:
            if kng_instance.rag and kng_instance.rag.lightrag:
                lightrag = kng_instance.rag.lightrag
                # Persist all storages
                storages_to_persist = [
                    ("text_chunks", lightrag.text_chunks),
                    ("chunks_vdb", lightrag.chunks_vdb),
                    ("full_docs", lightrag.full_docs),
                    ("doc_status", lightrag.doc_status),
                    ("full_entities", lightrag.full_entities),
                    ("full_relations", lightrag.full_relations),
                    ("entity_chunks", lightrag.entity_chunks),
                    ("relation_chunks", lightrag.relation_chunks),
                    ("entities_vdb", lightrag.entities_vdb),
                    ("relationships_vdb", lightrag.relationships_vdb),
                    ("chunk_entity_relation_graph", lightrag.chunk_entity_relation_graph),
                    ("llm_response_cache", lightrag.llm_response_cache),
                ]
                
                for name, storage in storages_to_persist:
                    if storage and hasattr(storage, 'index_done_callback'):
                        try:
                            await storage.index_done_callback()
                            logger.info(f"[Persist] {name}: success")
                        except Exception as e:
                            logger.warning(f"[Persist] {name}: failed - {e}")

                try:
                    bm25_index = await rebuild_bm25_index(lightrag)
                    logger.info(
                        "[Persist] bm25_chunks_index: %d documents",
                        len(bm25_index.document_lengths),
                    )
                except Exception as e:
                    logger.warning(f"[Persist] bm25_chunks_index: failed - {e}")
                 
                logger.info("All data persisted to disk successfully")
            else:
                logger.warning("RAG instance not available, skipping data persistence")
        except Exception as e:
            logger.error(f"Error persisting data to disk: {e}")
            import traceback
            logger.error(traceback.format_exc())

        # Send completion message with final progress data
        await tracker.send_scan_complete(
            duration=duration,
            processed_files=kng_instance.scan_progress.processed_files,
            failed_files=kng_instance.scan_progress.failed_files,
            kng_instance=kng_instance,
        )

    except asyncio.CancelledError:
        await tracker.send_scan_error("Scan was cancelled", "cancelled")
        raise
    except Exception as e:
        import traceback
        error_traceback = traceback.format_exc()
        print(f"Scan error traceback: {error_traceback}", file=sys.stderr, flush=True)
        await tracker.send_scan_error(str(e), type(e).__name__)
        raise
    finally:
        # Close HTTP client
        await tracker.close()


def main():
    """Main entry point for the scanning script"""
    parser = argparse.ArgumentParser(description="KnG Standalone Scanner")
    parser.add_argument("input_dir", help="Input directory to scan")
    parser.add_argument("--data-dir", default=None, help="Data directory path (required for scan mode, optional for completion mode)")
    parser.add_argument("--api-key", default=os.getenv("KNG_OPENAI_API_KEY"), help="API key for LLM (defaults to KNG_OPENAI_API_KEY env var)")
    parser.add_argument("--base-url", default=os.getenv("KNG_BASE_URL"), help="Base URL for API (defaults to KNG_BASE_URL env var)")
    parser.add_argument("--llm-base-url", default=os.getenv("KNG_LLM_BASE_URL"), help="LLM base URL (defaults to KNG_LLM_BASE_URL env var)")
    parser.add_argument("--embed-base-url", default=os.getenv("KNG_EMBED_BASE_URL"), help="Embedding base URL (defaults to KNG_EMBED_BASE_URL env var)")
    parser.add_argument("--vlm-base-url", default=os.getenv("KNG_VLM_BASE_URL"), help="Vision LLM base URL (defaults to KNG_VLM_BASE_URL env var)")
    parser.add_argument("--llm-api-key", default=os.getenv("KNG_LLM_API_KEY"), help="LLM API key (defaults to KNG_LLM_API_KEY env var)")
    parser.add_argument("--embed-api-key", default=os.getenv("KNG_EMBED_API_KEY"), help="Embedding API key (defaults to KNG_EMBED_API_KEY env var)")
    parser.add_argument("--vlm-api-key", default=os.getenv("KNG_VLM_API_KEY"), help="Vision LLM API key (defaults to KNG_VLM_API_KEY env var)")
    parser.add_argument("--llm-model-name", default=os.getenv("KNG_LLM_MODEL_NAME"), help="LLM model name (defaults to KNG_LLM_MODEL_NAME env var)")
    parser.add_argument("--embed-model-name", default=os.getenv("KNG_EMBED_MODEL_NAME"), help="Embedding model name (defaults to KNG_EMBED_MODEL_NAME env var)")
    parser.add_argument("--rerank-base-url", default=os.getenv("KNG_RERANK_BASE_URL"), help="Rerank base URL (defaults to KNG_RERANK_BASE_URL env var)")
    parser.add_argument("--rerank-api-key", default=os.getenv("KNG_RERANK_API_KEY"), help="Rerank API key (defaults to KNG_RERANK_API_KEY env var)")
    parser.add_argument("--rerank-model-name", default=os.getenv("KNG_RERANK_MODEL_NAME"), help="Rerank model name (defaults to KNG_RERANK_MODEL_NAME env var)")
    parser.add_argument("--vlm-model-name", default=os.getenv("KNG_VLM_MODEL_NAME"), help="Vision LLM model name (defaults to KNG_VLM_MODEL_NAME env var)")
    parser.add_argument("--is-force", action="store_true", help="Force scan (reset all data)")
    parser.add_argument("--skip-entity-extraction", action="store_true", help="Skip entity extraction, only chunk documents")
    parser.add_argument("--callback-url", default=None, help="Callback URL for progress updates")
    parser.add_argument("--session-id", default=None, help="Session ID for callback authentication")
    parser.add_argument("--exclude-patterns", nargs="*", default=[], help="Regex patterns to exclude files/dirs from scanning")
    parser.add_argument("--no-image", action="store_true", help="Disable image processing")
    parser.add_argument("--no-table", action="store_true", help="Disable table processing")
    parser.add_argument("--no-equation", action="store_true", help="Disable equation processing")
    parser.add_argument("--parser", default=os.getenv("PARSER", "hybrid"), choices=["hybrid", "mineru", "docling"], help="Document parser (defaults to PARSER env var or hybrid)")
    parser.add_argument("--mineru-api-url", default=os.getenv("MINERU_API_URL"), help="MinerU API server URL for remote parsing (defaults to MINERU_API_URL env var)")
    parser.add_argument("--docling-api-url", default=os.getenv("DOCLING_API_URL"), help="Docling API server URL for remote parsing (defaults to DOCLING_API_URL env var)")
    parser.add_argument("--llm-max-tokens", type=int, default=int(os.getenv("KNG_LLM_MAX_TOKENS", "0")), help="Max output tokens for LLM (0=unlimited)")
    parser.add_argument("--vlm-max-tokens", type=int, default=int(os.getenv("KNG_VLM_MAX_TOKENS", "0")), help="Max output tokens for VLM (0=unlimited)")
    parser.add_argument("--embed-max-token-size", type=int, default=int(os.getenv("KNG_EMBED_MAX_TOKEN_SIZE", "8192")), help="Max input token size for embedding model")

    # Completion mode arguments
    parser.add_argument("--completion-mode", action="store_true", help="Run in completion mode (temporary KB query) instead of scan")
    parser.add_argument("--completion-question", default=None, help="Question for completion mode")
    parser.add_argument("--completion-system-prompt", default=None, help="System prompt for completion mode")

    parser.add_argument("--completion-stream", action="store_true", help="Stream LLM output in completion mode")
    parser.add_argument("--completion-callback-url", default=None, help="Callback URL for completion results")
    parser.add_argument("--completion-session-id", default=None, help="Session ID for completion callbacks")
    parser.add_argument("--completion-file-paths", nargs="*", default=[], help="File paths (relative to input_dir) to scan in completion mode")
    parser.add_argument("--completion-no-image", action="store_true", help="Disable image processing in completion mode")
    parser.add_argument("--completion-no-table", action="store_true", help="Disable table processing in completion mode")
    parser.add_argument("--completion-no-equation", action="store_true", help="Disable equation processing in completion mode")
    parser.add_argument("--completion-scan-callback-url", default=None, help="Scan progress callback URL for reporting parsing progress to SystemStatus")
    parser.add_argument("--completion-scan-session-id", default=None, help="Scan session ID for scan progress callbacks")
    parser.add_argument("--completion-top-k", type=int, default=None, help="Top K for query in completion mode")
    parser.add_argument("--completion-response-type", default=None, help="Response type for query in completion mode")
    parser.add_argument("--completion-user-prompt", default=None, help="Extra user prompt for query in completion mode")
    parser.add_argument(
        "--completion-retrieval-mode",
        choices=["semantic", "exact", "expanded"],
        default="semantic",
        help="Retrieval strategy for completion mode",
    )

    args = parser.parse_args()

    # Configure logging
    configure_logging()

    # Dispatch to completion mode if requested
    if args.completion_mode:
        try:
            asyncio.run(
                run_completion(
                    input_dir=args.input_dir,
                    data_dir=args.data_dir,
                    api_key=args.api_key,
                    base_url=args.base_url,
                    llm_model_name=args.llm_model_name,
                    embed_model_name=args.embed_model_name,
                    question=args.completion_question,
                    system_prompt=args.completion_system_prompt,
                    stream=args.completion_stream,
                    callback_url=args.completion_callback_url,
                    session_id=args.completion_session_id,
                    llm_base_url=args.llm_base_url,
                    embed_base_url=args.embed_base_url,
                    llm_api_key=args.llm_api_key,
                    embed_api_key=args.embed_api_key,
                    vlm_model_name=args.vlm_model_name,
                    vlm_base_url=args.vlm_base_url,
                    vlm_api_key=args.vlm_api_key,
                    rerank_model_name=args.rerank_model_name,
                    rerank_base_url=args.rerank_base_url,
                    rerank_api_key=args.rerank_api_key,
                    llm_max_tokens=args.llm_max_tokens,
                    vlm_max_tokens=args.vlm_max_tokens,
                    embed_max_token_size=args.embed_max_token_size,
                    parser=args.parser,
                    mineru_api_url=args.mineru_api_url,
                    docling_api_url=args.docling_api_url,
                    file_paths=args.completion_file_paths,
                    enable_image=not args.completion_no_image,
                    enable_table=not args.completion_no_table,
                    enable_equation=not args.completion_no_equation,
                    scan_callback_url=args.completion_scan_callback_url,
                    scan_session_id=args.completion_scan_session_id,
                    top_k=args.completion_top_k,
                    response_type=args.completion_response_type,
                    user_prompt=args.completion_user_prompt,
                    retrieval_mode=args.completion_retrieval_mode,
                )
            )
        except Exception:
            sys.exit(1)
        return

    # Run the scan
    if not args.data_dir:
        parser.error("--data-dir is required for scan mode")
    try:
        asyncio.run(
            run_scan(
                input_dir=args.input_dir,
                data_dir=args.data_dir,
                api_key=args.api_key,
                base_url=args.base_url,
                llm_model_name=args.llm_model_name,
                embed_model_name=args.embed_model_name,
                vlm_model_name=args.vlm_model_name,
                llm_base_url=args.llm_base_url,
                embed_base_url=args.embed_base_url,
                vlm_base_url=args.vlm_base_url,
                llm_api_key=args.llm_api_key,
                embed_api_key=args.embed_api_key,
                vlm_api_key=args.vlm_api_key,
                rerank_model_name=args.rerank_model_name,
                rerank_base_url=args.rerank_base_url,
                rerank_api_key=args.rerank_api_key,
                is_force=args.is_force,
                skip_entity_extraction=args.skip_entity_extraction,
                callback_url=args.callback_url,
                session_id=args.session_id,
                exclude_patterns=args.exclude_patterns,
                enable_image=not args.no_image,
                enable_table=not args.no_table,
                enable_equation=not args.no_equation,
                parser=args.parser,
                mineru_api_url=args.mineru_api_url,
                docling_api_url=args.docling_api_url,
                llm_max_tokens=args.llm_max_tokens,
                vlm_max_tokens=args.vlm_max_tokens,
                embed_max_token_size=args.embed_max_token_size,
            )
        )
    except Exception as e:
        # Error already sent via tracker, just exit with error code
        sys.exit(1)


if __name__ == "__main__":
    main()

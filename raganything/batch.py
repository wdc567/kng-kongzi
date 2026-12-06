"""
Batch processing functionality for RAGAnything

Contains methods for processing multiple documents in batch mode
"""

import asyncio
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional, TYPE_CHECKING
import time
import os

from .batch_parser import BatchParser, BatchProcessingResult

if TYPE_CHECKING:
    from .config import RAGAnythingConfig


def _normalized_file_name(file_path: str | Path) -> str:
    return Path(str(file_path).replace("\\", "/")).name.casefold()


def _normalized_relative_path(file_path: str | Path) -> str:
    return str(file_path).replace("\\", "/").lstrip("/").casefold()


def _is_document_storage_healthy(
    doc_id: str,
    status: dict[str, Any],
    full_docs: dict[str, dict[str, Any]],
    kv_chunks: dict[str, dict[str, Any]],
    vdb_chunks: list[dict[str, Any]],
) -> tuple[bool, str]:
    """Validate one indexed document without relying on chunks_list alone."""
    raw_status = status.get("status")
    if str(getattr(raw_status, "value", raw_status)).lower() != "processed":
        return False, f"status={raw_status}"
    metadata = status.get("metadata") or {}
    if metadata.get("completed_without_text") is True:
        if status.get("chunks_count") not in (None, 0):
            return False, "completed-without-text document has chunks_count"
        if status.get("chunks_list"):
            return False, "completed-without-text document has listed chunks"
        return True, ""
    if doc_id not in full_docs:
        return False, "full document is missing"

    listed = set(status.get("chunks_list") or [])
    chunks_count = status.get("chunks_count")
    if not listed:
        return False, "chunks_list is empty"
    if chunks_count != len(listed):
        return False, "chunks_count does not match chunks_list"

    kv_ids = set(kv_chunks)
    vdb_by_id = {
        item.get("__id__") or item.get("id"): item
        for item in vdb_chunks
        if isinstance(item, dict) and (item.get("__id__") or item.get("id"))
    }
    missing_kv = listed - kv_ids
    missing_vdb = listed - set(vdb_by_id)
    if missing_kv or missing_vdb:
        return False, "listed chunks are missing from storage"
    if any(
        kv_chunks[chunk_id].get("full_doc_id") != doc_id
        or vdb_by_id[chunk_id].get("full_doc_id") != doc_id
        for chunk_id in listed
    ):
        return False, "listed chunks are owned by another document"

    owned_kv = {
        chunk_id
        for chunk_id, chunk in kv_chunks.items()
        if isinstance(chunk, dict) and chunk.get("full_doc_id") == doc_id
    }
    owned_vdb = {
        chunk_id
        for chunk_id, chunk in vdb_by_id.items()
        if chunk.get("full_doc_id") == doc_id
    }
    if (owned_kv | owned_vdb) - listed:
        return False, "unlisted chunks are still owned by the document"

    order_counts: dict[int, int] = {}
    for chunk_id in listed:
        chunk = kv_chunks.get(chunk_id)
        if not isinstance(chunk, dict) or chunk.get("full_doc_id") != doc_id:
            continue
        order_index = chunk.get("chunk_order_index")
        if not isinstance(order_index, int):
            continue
        order_counts[order_index] = order_counts.get(order_index, 0) + 1
    if any(count > 1 for count in order_counts.values()):
        return False, "duplicate chunk_order_index values"

    return True, ""


class BatchMixin:
    """BatchMixin class containing batch processing functionality for RAGAnything"""

    # Type hints for mixin attributes (will be available when mixed into RAGAnything)
    config: "RAGAnythingConfig"
    logger: logging.Logger

    # Type hints for methods that will be available from other mixins
    async def _ensure_lightrag_initialized(self) -> None: ...
    async def process_document_complete(self, file_path: str, **kwargs) -> None: ...

    # ==========================================
    # ORIGINAL BATCH PROCESSING METHOD (RESTORED)
    # ==========================================

    async def process_folder_complete(
        self,
        folder_path: str,
        output_dir: str = None,
        parse_method: str = None,
        display_stats: bool = None,
        split_by_character: str | None = None,
        split_by_character_only: bool = False,
        file_extensions: Optional[List[str]] = None,
        recursive: bool = None,
        max_workers: int = None,
        cleanup_deleted_files: bool = True,  # New parameter to enable cleanup
        progress_callback=None,  # Callback for progress updates
        exclude_dirs: Optional[List[str]] = None,  # List of directories to exclude
        exclude_files: Optional[List[str | Path]] = None,  # Exact files to exclude
        exclude_patterns: Optional[List[str]] = None,  # List of regex patterns to exclude files/dirs
    ):
        """
        Process all supported files in a folder

        Args:
            folder_path: Path to the folder containing files to process
            output_dir: Directory for parsed outputs (optional)
            parse_method: Parsing method to use (optional)
            display_stats: Whether to display statistics (optional)
            split_by_character: Character to split by (optional)
            split_by_character_only: Whether to split only by character (optional)
            file_extensions: List of file extensions to process (optional)
            recursive: Whether to process folders recursively (optional)
            max_workers: Maximum number of workers for concurrent processing (optional)
            cleanup_deleted_files: Whether to clean up documents for files that no longer exist (default: True)
            progress_callback: Optional callback function for progress updates (total, processed, failed, current_file)
            exclude_dirs: Optional list of directory paths to exclude from processing
            exclude_files: Optional list of exact file paths to exclude from processing
        """
        if output_dir is None:
            output_dir = self.config.parser_output_dir
        if parse_method is None:
            parse_method = self.config.parse_method
        if display_stats is None:
            display_stats = True
        if file_extensions is None:
            file_extensions = self.config.supported_file_extensions
        if recursive is None:
            recursive = self.config.recursive_folder_processing
        if max_workers is None:
            max_workers = self.config.max_concurrent_files

        await self._ensure_lightrag_initialized()

        # Get all files in the folder
        folder_path_obj = Path(folder_path)
        if not folder_path_obj.exists():
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        # Normalize exclude_dirs to absolute paths for comparison
        exclude_dirs_normalized = set()
        if exclude_dirs:
            for exclude_dir in exclude_dirs:
                exclude_path = Path(exclude_dir)
                if exclude_path.exists():
                    exclude_dirs_normalized.add(exclude_path.resolve())

        exclude_files_normalized = {
            Path(exclude_file).resolve() for exclude_file in (exclude_files or [])
        }

        # Collect files with case-insensitive extension matching. Path.glob is
        # case-sensitive on Linux, which otherwise skips names such as .JPG.
        normalized_extensions = {ext.lower() for ext in file_extensions}
        file_candidates = (
            folder_path_obj.rglob("*") if recursive else folder_path_obj.glob("*")
        )
        files_to_process = [
            file_path
            for file_path in file_candidates
            if file_path.is_file()
            and file_path.suffix.lower() in normalized_extensions
        ]

        if exclude_files_normalized:
            selected_files = []
            for file_path in files_to_process:
                if file_path.resolve() in exclude_files_normalized:
                    self.logger.info(
                        "Skipping explicitly excluded file during ingestion: %s",
                        file_path.relative_to(folder_path_obj),
                    )
                    continue
                selected_files.append(file_path)
            files_to_process = selected_files

        # Filter out files that are inside excluded directories
        if exclude_dirs_normalized:
            filtered_files = []
            for file_path in files_to_process:
                file_resolved = file_path.resolve()
                is_excluded = any(
                    str(file_resolved).startswith(str(exclude_dir))
                    for exclude_dir in exclude_dirs_normalized
                )
                if not is_excluded:
                    filtered_files.append(file_path)
            files_to_process = filtered_files

        # Filter out files whose any path component matches an exclude pattern
        if exclude_patterns:
            import re
            compiled = [re.compile(p) for p in exclude_patterns]
            filtered_files = []
            for file_path in files_to_process:
                parts = file_path.parts
                if not any(pat.search(part) for pat in compiled for part in parts):
                    filtered_files.append(file_path)
            files_to_process = filtered_files

        files_to_process, duplicate_name_files = _deduplicate_files_by_name(
            files_to_process, folder_path_obj
        )
        for duplicate_path in duplicate_name_files:
            self.logger.info(
                "Skipping duplicate file name during ingestion: %s",
                duplicate_path.relative_to(folder_path_obj),
            )

        self.logger.info(
            f"Found {len(files_to_process)} files to process in {folder_path}"
        )
        had_selected_files = bool(files_to_process)

        # Incremental scan preflight happens before any parser is invoked:
        # remove stale/duplicate records, validate chunk integrity and skip
        # healthy unchanged files.
        if cleanup_deleted_files:
            files_to_process, skipped_files = (
                await self._prepare_incremental_files(
                    folder_path_obj,
                    files_to_process,
                    parse_method,
                    split_by_character,
                    split_by_character_only,
                )
            )
            for skipped_file in skipped_files:
                self.logger.info(
                    "Skipping healthy indexed file before parsing: %s",
                    skipped_file.relative_to(folder_path_obj),
                )

        if not files_to_process:
            if had_selected_files:
                self.logger.info("All selected files are already indexed and healthy")
            else:
                self.logger.warning(
                    "No supported files found; stale indexed documents were cleaned"
                )
            if progress_callback:
                await progress_callback(
                    total=0,
                    processed=0,
                    failed=0,
                    all_files=[],
                )
            return

        # Process files with controlled concurrency
        semaphore = asyncio.Semaphore(max_workers)
        tasks = []

        # Track processed files for progress reporting
        processed_count = 0
        failed_count = 0

        # Notify callback with full file list before processing starts
        if progress_callback:
            await progress_callback(
                total=len(files_to_process),
                processed=0,
                failed=0,
                all_files=[str(f) for f in files_to_process],
            )

        async def process_single_file(file_path: Path):
            nonlocal processed_count, failed_count
            async with semaphore:
                is_in_subdir = (
                    lambda file_path, dir_path: len(
                        file_path.relative_to(dir_path).parents
                    )
                    > 1
                )(file_path, folder_path_obj)

                # Report current file being processed
                if progress_callback:
                    await progress_callback(
                        total=len(files_to_process),
                        processed=processed_count,
                        failed=failed_count,
                        current_file=str(file_path),
                        current_file_stage="parsing",
                        current_file_stage_progress=0,
                    )

                try:
                    result = await self.process_document_complete(
                        str(file_path),
                        output_dir=(
                            output_dir
                            if not is_in_subdir
                            else str(
                                output_dir
                                / file_path.parent.relative_to(folder_path_obj)
                            )
                        ),
                        parse_method=parse_method,
                        split_by_character=split_by_character,
                        split_by_character_only=split_by_character_only,
                        file_name=(
                            None
                            if not is_in_subdir
                            else str(file_path.relative_to(folder_path_obj))
                        ),
                        progress_callback=progress_callback,
                    )
                    if result:
                        processed_count += 1
                        if progress_callback:
                            await progress_callback(
                                total=len(files_to_process),
                                processed=processed_count,
                                failed=failed_count,
                                current_file=str(file_path),
                                current_file_stage="completed",
                                current_file_stage_progress=100,
                            )
                        return True, str(file_path), None
                    else:
                        # process_document_complete returned False — file failed internally
                        failed_count += 1
                        # Retrieve error message from doc_status
                        error_msg = "Processing failed"
                        try:
                            file_name = str(file_path.relative_to(folder_path_obj)) if is_in_subdir else str(file_path)
                            doc_pre_id = f"doc-pre-{file_name}"
                            doc_status_data = await self.lightrag.doc_status.get_by_id(doc_pre_id)
                            if doc_status_data and isinstance(doc_status_data, dict):
                                error_msg = doc_status_data.get("error_msg", error_msg) or error_msg
                        except Exception:
                            pass
                        self.logger.error(f"Failed to process {file_path}: {error_msg}")
                        if progress_callback:
                            await progress_callback(
                                total=len(files_to_process),
                                processed=processed_count,
                                failed=failed_count,
                                current_file=str(file_path),
                                file_error=error_msg,
                            )
                        return False, str(file_path), error_msg
                except asyncio.CancelledError:
                    # Re-raise CancelledError to stop processing
                    raise
                except Exception as e:
                    self.logger.error(f"Failed to process {file_path}: {str(e)}")
                    failed_count += 1
                    if progress_callback:
                        await progress_callback(
                            total=len(files_to_process),
                            processed=processed_count,
                            failed=failed_count,
                            current_file=str(file_path),
                            file_error=str(e),
                        )
                    return False, str(file_path), str(e)

        # Create tasks for all files
        for file_path in files_to_process:
            task = asyncio.create_task(process_single_file(file_path))
            tasks.append(task)

        # Wait for all tasks to complete, but handle CancelledError specially
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            # Cancel all remaining tasks
            for task in tasks:
                if not task.done():
                    task.cancel()
            # Wait for all tasks to finish cancelling
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

        # Process results
        successful_files = []
        failed_files = []
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                # Re-raise to stop processing
                raise
            elif isinstance(result, Exception):
                failed_files.append(("unknown", str(result)))
            else:
                success, file_path, error = result
                if success:
                    successful_files.append(file_path)
                else:
                    failed_files.append((file_path, error))

        # Display statistics if requested
        if display_stats:
            self.logger.info("Processing complete!")
            self.logger.info(f"  Successful: {len(successful_files)} files")
            self.logger.info(f"  Failed: {len(failed_files)} files")
            if failed_files:
                self.logger.warning("Failed files:")
                for file_path, error in failed_files:
                    self.logger.warning(f"  - {file_path}: {error}")

    async def _prepare_incremental_files(
        self,
        folder_path: Path,
        selected_files: List[Path],
        parse_method: str | None,
        split_by_character: str | None,
        split_by_character_only: bool,
    ) -> tuple[List[Path], List[Path]]:
        """Return only files that need parsing, cleaning old records first."""
        full_docs = await self.lightrag.full_docs.get_all()
        kv_chunks = await self.lightrag.text_chunks.get_all()
        vdb_chunks = await self.lightrag.chunks_vdb.get_all()

        doc_status_storage = self.lightrag.doc_status
        async with doc_status_storage._storage_lock:
            all_statuses = {
                doc_id: dict(status)
                for doc_id, status in doc_status_storage._data.items()
                if (
                    isinstance(status, dict)
                    and doc_id.startswith("doc-")
                    and not doc_id.startswith("doc-pre-")
                )
            }

        docs_by_name: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for doc_id, status in all_statuses.items():
            name = _normalized_file_name(status.get("file_path", ""))
            if name:
                docs_by_name.setdefault(name, []).append((doc_id, status))

        selected_by_name = {
            _normalized_file_name(path.name): path for path in selected_files
        }
        stale_doc_ids = [
            doc_id
            for name, docs in docs_by_name.items()
            if name not in selected_by_name
            for doc_id, _ in docs
        ]
        for doc_id in stale_doc_ids:
            await self._delete_for_incremental_scan(
                doc_id, "source file no longer exists"
            )

        files_to_parse: list[Path] = []
        skipped_files: list[Path] = []

        for file_path in selected_files:
            name = _normalized_file_name(file_path.name)
            candidates = docs_by_name.get(name, [])
            relative_path = _normalized_relative_path(
                file_path.relative_to(folder_path)
            )
            fingerprint = self._build_source_file_fingerprint(file_path)
            is_tabular = file_path.suffix.lower() in {
                ".csv",
                ".tsv",
                ".xlsx",
                ".xls",
            }
            expected_config = self._build_ingestion_config_signature(
                parse_method,
                "\n" if is_tabular else split_by_character,
                True if is_tabular else split_by_character_only,
                file_path,
            )
            healthy_doc_id: str | None = None

            for doc_id, status in candidates:
                metadata = status.get("metadata") or {}
                stored_source = metadata.get("source_file") or {}
                stored_config = metadata.get("ingestion_config")
                # The DOCX routing marker was introduced after text-only DOCX
                # files were already correctly handled by Docling.  Treat
                # those legacy records as equivalent so only visual/empty
                # DOCX files are rebuilt after the routing upgrade.
                if (
                    isinstance(stored_config, dict)
                    and "parser_route" not in stored_config
                    and expected_config.get("parser_route")
                    == "docx-docling-text-v1"
                ):
                    stored_config = {
                        **stored_config,
                        "parser_route": "docx-docling-text-v1",
                    }
                source_matches = (
                    stored_source.get("sha256") == fingerprint["sha256"]
                    and stored_source.get("size") == fingerprint["size"]
                    and _normalized_relative_path(
                        stored_source.get("relative_path", "")
                    )
                    == relative_path
                )
                config_matches = stored_config == expected_config
                storage_healthy, reason = _is_document_storage_healthy(
                    doc_id,
                    status,
                    full_docs,
                    kv_chunks,
                    vdb_chunks,
                )
                if source_matches and config_matches and storage_healthy:
                    healthy_doc_id = doc_id
                    break
                self.logger.info(
                    "Indexed file requires rebuild: %s (%s%s%s)",
                    file_path,
                    "" if source_matches else "source changed or legacy metadata; ",
                    "" if config_matches else "ingestion config changed; ",
                    "" if storage_healthy else reason,
                )

            if healthy_doc_id is not None:
                cleanup_ok = True
                for doc_id, _ in candidates:
                    if doc_id != healthy_doc_id:
                        cleanup_ok = (
                            await self._delete_for_incremental_scan(
                                doc_id, "historical duplicate filename"
                            )
                            and cleanup_ok
                        )
                if cleanup_ok:
                    skipped_files.append(file_path)
                else:
                    # Do not parse on top of a record that could not be removed.
                    self.logger.error(
                        "Skipping %s because duplicate cleanup failed", file_path
                    )
                continue

            cleanup_ok = True
            for doc_id, _ in candidates:
                cleanup_ok = (
                    await self._delete_for_incremental_scan(
                        doc_id, "changed or inconsistent indexed document"
                    )
                    and cleanup_ok
                )
            if cleanup_ok:
                files_to_parse.append(file_path)
            else:
                self.logger.error(
                    "Skipping %s because old indexed data could not be cleaned",
                    file_path,
                )

        return files_to_parse, skipped_files

    async def _delete_for_incremental_scan(self, doc_id: str, reason: str) -> bool:
        self.logger.info("Deleting indexed document %s: %s", doc_id, reason)
        try:
            result = await self.lightrag.adelete_by_doc_id(
                doc_id, delete_llm_cache=True
            )
        except Exception as exc:
            self.logger.error("Failed to delete indexed document %s: %s", doc_id, exc)
            return False
        if result.status != "success":
            self.logger.error(
                "Failed to delete indexed document %s: %s",
                doc_id,
                result.message,
            )
            return False
        return True

    async def _cleanup_deleted_documents(
        self,
        folder_path: str,
        files_to_process: List[Path],
        file_extensions: Optional[List[str]] = None,
        recursive: bool = True,
    ):
        """
        Clean up documents for files that no longer exist in the folder.

        This method:
        1. Gets all documents from LightRAG doc_status storage
        2. Gets all existing files from the folder
        3. Compares and identifies documents whose files no longer exist
        4. Deletes those documents from LightRAG using adelete_by_doc_id
        5. Deep cleanup: scans all storage systems for orphaned data

        Args:
            folder_path: Path to the folder being processed
            files_to_process: List of file paths that currently exist in the folder
            file_extensions: List of supported file extensions
            recursive: Whether the folder is processed recursively
        """
        try:
            folder_path_obj = Path(folder_path).resolve()
            self.logger.info(f"=== Starting cleanup for folder: {folder_path_obj} ===")

            # Step 1: Get all existing files in the folder (normalized relative paths)
            existing_relative_paths = set()
            for file_path in files_to_process:
                try:
                    rel_path = str(Path(file_path).relative_to(folder_path_obj))
                    existing_relative_paths.add(rel_path)
                except ValueError:
                    # File is not under folder_path_obj, use absolute path
                    existing_relative_paths.add(str(file_path))

            self.logger.info(f"Found {len(existing_relative_paths)} existing files")
            self.logger.debug(f"Existing relative paths: {existing_relative_paths}")

            # Step 2: Get all documents from LightRAG doc_status storage
            doc_status_storage = self.lightrag.doc_status
            all_docs = []

            async with doc_status_storage._storage_lock:
                for doc_id, doc_data in doc_status_storage._data.items():
                    doc_file_path = doc_data.get("file_path", "")
                    if not doc_file_path:
                        continue
                    all_docs.append((doc_id, doc_data))

            self.logger.info(f"Found {len(all_docs)} documents in LightRAG storage")

            # Step 3: Compare and identify documents to delete
            docs_to_delete = []
            docs_to_keep = []

            for doc_id, doc_data in all_docs:
                doc_file_path = doc_data.get("file_path", "")

                # Normalize the document's file path for comparison
                normalized_doc_path = os.path.normpath(doc_file_path)

                # Check if this document's file exists in the folder
                file_exists = (
                    doc_file_path in existing_relative_paths or
                    normalized_doc_path in existing_relative_paths or
                    (folder_path_obj / doc_file_path.lstrip('/')).exists()
                )

                if file_exists:
                    docs_to_keep.append((doc_id, doc_file_path))
                else:
                    docs_to_delete.append((doc_id, doc_file_path))

            self.logger.info(f"Documents to keep: {len(docs_to_keep)}, to delete: {len(docs_to_delete)}")

            # Step 4: Delete documents whose files no longer exist
            deleted_count = 0
            failed_count = 0

            for doc_id, doc_file_path in docs_to_delete:
                self.logger.info(f"❌ File no longer exists, deleting document: {doc_id} (file_path: {doc_file_path})")
                try:
                    result = await self.lightrag.adelete_by_doc_id(doc_id, delete_llm_cache=True)
                    if result.status == "success":
                        deleted_count += 1
                        self.logger.info(f"✅ Successfully deleted document: {doc_id}")
                    else:
                        self.logger.warning(f"⚠️ Failed to delete document {doc_id}: {result.status}")
                        failed_count += 1
                except Exception as delete_error:
                    self.logger.error(f"❌ Error deleting document {doc_id}: {delete_error}")
                    failed_count += 1

            self.logger.info(f"=== Phase 1 complete: {deleted_count} deleted, {failed_count} failed, {len(docs_to_keep)} kept ===")

            # Step 5: Deep cleanup - scan all storage systems for orphaned data
            # This handles cases where adelete_by_doc_id may have failed or left residual data
            await self._deep_cleanup_orphaned_data(folder_path_obj, existing_relative_paths)

        except Exception as e:
            self.logger.error(f"Error during cleanup of deleted documents: {e}")
            import traceback
            self.logger.error(traceback.format_exc())

    async def _deep_cleanup_orphaned_data(
        self,
        folder_path_obj: Path,
        existing_relative_paths: set,
    ):
        """
        Deep cleanup of orphaned data from all storage systems.

        Scans text_chunks, full_entities, full_relations, entities_vdb,
        relationships_vdb, and graphml for any data referencing file paths
        that no longer exist, and removes orphaned entries.

        Args:
            folder_path_obj: Resolved Path object of the folder
            existing_relative_paths: Set of existing file relative paths
        """
        try:
            self.logger.info("=== Starting Phase 2: Deep cleanup of orphaned data ===")
            orphan_count = 0

            # 1. Clean text_chunks storage - scan for chunks with orphaned file_path
            text_chunks = self.lightrag.text_chunks
            async with text_chunks._storage_lock:
                chunks_to_delete = []
                for chunk_id, chunk_data in text_chunks._data.items():
                    chunk_file_path = chunk_data.get("file_path", "")
                    if not chunk_file_path:
                        continue

                    # Check if file exists
                    if not self._file_exists(folder_path_obj, chunk_file_path, existing_relative_paths):
                        chunks_to_delete.append(chunk_id)
                        orphan_count += 1

                if chunks_to_delete:
                    await text_chunks.delete(chunks_to_delete)
                    self.logger.info(f"  Deleted {len(chunks_to_delete)} orphaned text chunks")

            # 2. Clean full_entities - scan for entities with all orphaned file_paths
            full_entities = self.lightrag.full_entities
            async with full_entities._storage_lock:
                entities_to_delete = []
                for doc_id, entity_data in full_entities._data.items():
                    entity_file_paths = entity_data.get("file_paths", [])
                    if not entity_file_paths:
                        continue

                    # Check if ANY file_path still exists
                    has_existing = any(
                        self._file_exists(folder_path_obj, fp, existing_relative_paths)
                        for fp in entity_file_paths
                    )

                    if not has_existing:
                        entities_to_delete.append(doc_id)
                        orphan_count += 1

                if entities_to_delete:
                    await full_entities.delete(entities_to_delete)
                    self.logger.info(f"  Deleted {len(entities_to_delete)} orphaned full_entities")

            # 3. Clean full_relations - scan for relations with all orphaned file_paths
            full_relations = self.lightrag.full_relations
            async with full_relations._storage_lock:
                relations_to_delete = []
                for doc_id, rel_data in full_relations._data.items():
                    rel_file_paths = rel_data.get("file_paths", [])
                    if not rel_file_paths:
                        continue

                    # Check if ANY file_path still exists
                    has_existing = any(
                        self._file_exists(folder_path_obj, fp, existing_relative_paths)
                        for fp in rel_file_paths
                    )

                    if not has_existing:
                        relations_to_delete.append(doc_id)
                        orphan_count += 1

                if relations_to_delete:
                    await full_relations.delete(relations_to_delete)
                    self.logger.info(f"  Deleted {len(relations_to_delete)} orphaned full_relations")

            # 4. Clean entities_vdb - directly delete entries with orphaned file_path
            entities_vdb = self.lightrag.entities_vdb
            ids_to_delete = []

            # Get all entries from the vector DB
            all_entries = await entities_vdb.get_all()
            for item in all_entries:
                file_path = item.get("file_path", "")
                if file_path and not self._file_exists(folder_path_obj, file_path, existing_relative_paths):
                    ids_to_delete.append(item.get("__id__"))
                    orphan_count += 1

            if ids_to_delete:
                await entities_vdb.delete(ids_to_delete)
                self.logger.info(f"  Deleted {len(ids_to_delete)} orphaned entities_vdb entries")

            # 5. Clean relationships_vdb - directly delete entries with orphaned file_path
            relationships_vdb = self.lightrag.relationships_vdb
            ids_to_delete = []

            # Get all entries from the vector DB
            all_entries = await relationships_vdb.get_all()
            for item in all_entries:
                file_path = item.get("file_path", "")
                if file_path and not self._file_exists(folder_path_obj, file_path, existing_relative_paths):
                    ids_to_delete.append(item.get("__id__"))
                    orphan_count += 1

            if ids_to_delete:
                await relationships_vdb.delete(ids_to_delete)
                self.logger.info(f"  Deleted {len(ids_to_delete)} orphaned relationships_vdb entries")

            # 6. Clean graphml file - remove nodes and edges with orphaned file_path
            await self._clean_graphml_file(folder_path_obj, existing_relative_paths)

            # 7. Persist changes to all storage systems
            await self.lightrag.chunk_entity_relation_graph.index_done_callback()
            await self.lightrag.entities_vdb.index_done_callback()
            await self.lightrag.relationships_vdb.index_done_callback()
            await self.lightrag.chunks_vdb.index_done_callback()
            await self.lightrag.text_chunks.index_done_callback()
            await self.lightrag.full_entities.index_done_callback()
            await self.lightrag.full_relations.index_done_callback()

            self.logger.info(f"=== Phase 2 complete: {orphan_count} orphaned items removed ===")

        except Exception as e:
            self.logger.error(f"Error during deep cleanup: {e}")
            import traceback
            self.logger.error(traceback.format_exc())

    async def _clean_graphml_file(
        self,
        folder_path_obj: Path,
        existing_relative_paths: set,
    ):
        """
        Clean graphml file by removing nodes and edges with orphaned file_path.

        Args:
            folder_path_obj: Resolved Path object of the folder
            existing_relative_paths: Set of existing file relative paths
        """
        try:
            graph_storage = self.lightrag.chunk_entity_relation_graph

            async with graph_storage._storage_lock:
                graph = graph_storage._graph
                nodes_to_delete = []
                edges_to_delete = []

                # Find nodes with orphaned file_path
                for node_id in graph.nodes():
                    node_data = graph.nodes[node_id]
                    file_path = node_data.get("file_path", "")
                    if file_path and not self._file_exists(folder_path_obj, file_path, existing_relative_paths):
                        nodes_to_delete.append(node_id)

                # Find edges with orphaned file_path
                for src, tgt, edge_data in graph.edges(data=True):
                    file_path = edge_data.get("file_path", "")
                    if file_path and not self._file_exists(folder_path_obj, file_path, existing_relative_paths):
                        edges_to_delete.append((src, tgt))

                # Remove orphaned nodes (edges are auto-removed with nodes)
                for node_id in nodes_to_delete:
                    graph.remove_node(node_id)

                # Remove orphaned edges
                for src, tgt in edges_to_delete:
                    if graph.has_edge(src, tgt):
                        graph.remove_edge(src, tgt)

                orphan_count = len(nodes_to_delete) + len(edges_to_delete)
                if orphan_count > 0:
                    self.logger.info(f"  Removed {len(nodes_to_delete)} orphaned nodes and {len(edges_to_delete)} orphaned edges from graphml")

                # Save graphml file
                graph_storage.write_nx_graph(graph, graph_storage._graphml_xml_file, workspace=graph_storage.workspace)

        except Exception as e:
            self.logger.error(f"Error cleaning graphml file: {e}")
            import traceback
            self.logger.error(traceback.format_exc())

    def _file_exists(self, folder_path_obj: Path, file_path: str, existing_paths: set) -> bool:
        """
        Check if a file exists by checking multiple path representations.

        Args:
            folder_path_obj: Resolved Path object of the folder
            file_path: File path to check
            existing_paths: Set of existing file paths

        Returns:
            bool: True if file exists, False otherwise
        """
        normalized = os.path.normpath(file_path)
        full_path = folder_path_obj / file_path.lstrip('/')

        return (
            file_path in existing_paths or
            normalized in existing_paths or
            full_path.exists()
        )

    # ==========================================
    # NEW ENHANCED BATCH PROCESSING METHODS
    # ==========================================

    def process_documents_batch(
        self,
        file_paths: List[str],
        output_dir: Optional[str] = None,
        parse_method: Optional[str] = None,
        max_workers: Optional[int] = None,
        recursive: Optional[bool] = None,
        show_progress: bool = True,
        **kwargs,
    ) -> BatchProcessingResult:
        """
        Process multiple documents in batch using the new BatchParser

        Args:
            file_paths: List of file paths or directories to process
            output_dir: Output directory for parsed files
            parse_method: Parsing method to use
            max_workers: Maximum number of workers for parallel processing
            recursive: Whether to process directories recursively
            show_progress: Whether to show progress bar
            **kwargs: Additional arguments passed to the parser

        Returns:
            BatchProcessingResult: Results of the batch processing
        """
        # Use config defaults if not specified
        if output_dir is None:
            output_dir = self.config.parser_output_dir
        if parse_method is None:
            parse_method = self.config.parse_method
        if max_workers is None:
            max_workers = self.config.max_concurrent_files
        if recursive is None:
            recursive = self.config.recursive_folder_processing

        # Create batch parser
        batch_parser = BatchParser(
            parser_type=self.config.parser,
            max_workers=max_workers,
            show_progress=show_progress,
            skip_installation_check=True,  # Skip installation check for better UX
        )

        # Process batch
        return batch_parser.process_batch(
            file_paths=file_paths,
            output_dir=output_dir,
            parse_method=parse_method,
            recursive=recursive,
            **kwargs,
        )

    async def process_documents_batch_async(
        self,
        file_paths: List[str],
        output_dir: Optional[str] = None,
        parse_method: Optional[str] = None,
        max_workers: Optional[int] = None,
        recursive: Optional[bool] = None,
        show_progress: bool = True,
        **kwargs,
    ) -> BatchProcessingResult:
        """
        Asynchronously process multiple documents in batch

        Args:
            file_paths: List of file paths or directories to process
            output_dir: Output directory for parsed files
            parse_method: Parsing method to use
            max_workers: Maximum number of workers for parallel processing
            recursive: Whether to process directories recursively
            show_progress: Whether to show progress bar
            **kwargs: Additional arguments passed to the parser

        Returns:
            BatchProcessingResult: Results of the batch processing
        """
        # Use config defaults if not specified
        if output_dir is None:
            output_dir = self.config.parser_output_dir
        if parse_method is None:
            parse_method = self.config.parse_method
        if max_workers is None:
            max_workers = self.config.max_concurrent_files
        if recursive is None:
            recursive = self.config.recursive_folder_processing

        # Create batch parser
        batch_parser = BatchParser(
            parser_type=self.config.parser,
            max_workers=max_workers,
            show_progress=show_progress,
            skip_installation_check=True,  # Skip installation check for better UX
        )

        # Process batch asynchronously
        return await batch_parser.process_batch_async(
            file_paths=file_paths,
            output_dir=output_dir,
            parse_method=parse_method,
            recursive=recursive,
            **kwargs,
        )

    def get_supported_file_extensions(self) -> List[str]:
        """Get list of supported file extensions for batch processing"""
        batch_parser = BatchParser(parser_type=self.config.parser)
        return batch_parser.get_supported_extensions()

    def filter_supported_files(
        self, file_paths: List[str], recursive: Optional[bool] = None
    ) -> List[str]:
        """
        Filter file paths to only include supported file types

        Args:
            file_paths: List of file paths to filter
            recursive: Whether to process directories recursively

        Returns:
            List of supported file paths
        """
        if recursive is None:
            recursive = self.config.recursive_folder_processing

        batch_parser = BatchParser(parser_type=self.config.parser)
        return batch_parser.filter_supported_files(file_paths, recursive)

    async def process_documents_with_rag_batch(
        self,
        file_paths: List[str],
        output_dir: Optional[str] = None,
        parse_method: Optional[str] = None,
        max_workers: Optional[int] = None,
        recursive: Optional[bool] = None,
        show_progress: bool = True,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Process documents in batch and then add them to RAG

        This method combines document parsing and RAG insertion:
        1. First, parse all documents using batch processing
        2. Then, process each successfully parsed document with RAG

        Args:
            file_paths: List of file paths or directories to process
            output_dir: Output directory for parsed files
            parse_method: Parsing method to use
            max_workers: Maximum number of workers for parallel processing
            recursive: Whether to process directories recursively
            show_progress: Whether to show progress bar
            **kwargs: Additional arguments passed to the parser

        Returns:
            Dict containing both parse results and RAG processing results
        """
        start_time = time.time()

        # Use config defaults if not specified
        if output_dir is None:
            output_dir = self.config.parser_output_dir
        if parse_method is None:
            parse_method = self.config.parse_method
        if max_workers is None:
            max_workers = self.config.max_concurrent_files
        if recursive is None:
            recursive = self.config.recursive_folder_processing

        self.logger.info("Starting batch processing with RAG integration")

        # Step 1: Parse documents in batch
        parse_result = self.process_documents_batch(
            file_paths=file_paths,
            output_dir=output_dir,
            parse_method=parse_method,
            max_workers=max_workers,
            recursive=recursive,
            show_progress=show_progress,
            **kwargs,
        )

        # Step 2: Process with RAG
        # Initialize RAG system
        await self._ensure_lightrag_initialized()

        # Then, process each successful file with RAG
        rag_results = {}

        if parse_result.successful_files:
            self.logger.info(
                f"Processing {len(parse_result.successful_files)} files with RAG"
            )

            # Process files with RAG (this could be parallelized in the future)
            for file_path in parse_result.successful_files:
                try:
                    # Process the successfully parsed file with RAG
                    result = await self.process_document_complete(
                        file_path,
                        output_dir=output_dir,
                        parse_method=parse_method,
                        **kwargs,
                    )

                    if result:
                        rag_results[file_path] = {"status": "success", "processed": True}
                    else:
                        # process_document_complete returned False — file failed internally
                        error_msg = "Processing failed"
                        try:
                            doc_pre_id = f"doc-pre-{file_path}"
                            doc_status_data = await self.lightrag.doc_status.get_by_id(doc_pre_id)
                            if doc_status_data and isinstance(doc_status_data, dict):
                                error_msg = doc_status_data.get("error_msg", error_msg) or error_msg
                        except Exception:
                            pass
                        self.logger.error(f"Failed to process {file_path} with RAG: {error_msg}")
                        rag_results[file_path] = {
                            "status": "failed",
                            "error": error_msg,
                            "processed": False,
                        }

                except Exception as e:
                    self.logger.error(
                        f"Failed to process {file_path} with RAG: {str(e)}"
                    )
                    rag_results[file_path] = {
                        "status": "failed",
                        "error": str(e),
                        "processed": False,
                    }

        processing_time = time.time() - start_time

        return {
            "parse_result": parse_result,
            "rag_results": rag_results,
            "total_processing_time": processing_time,
            "successful_rag_files": len(
                [r for r in rag_results.values() if r["processed"]]
            ),
            "failed_rag_files": len(
                [r for r in rag_results.values() if not r["processed"]]
            ),
        }

def _deduplicate_files_by_name(files: List[Path], root: Path) -> tuple[List[Path], List[Path]]:
    """Keep one deterministic path for each case-insensitive file name."""
    ordered = sorted(
        files,
        key=lambda path: (
            len(path.relative_to(root).parts),
            path.relative_to(root).as_posix().casefold(),
        ),
    )
    kept: List[Path] = []
    duplicates: List[Path] = []
    seen_names: set[str] = set()
    for path in ordered:
        name_key = path.name.casefold()
        if name_key in seen_names:
            duplicates.append(path)
            continue
        seen_names.add(name_key)
        kept.append(path)
    return kept, duplicates

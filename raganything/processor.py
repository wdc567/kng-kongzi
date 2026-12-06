"""
Document processing functionality for RAGAnything

Contains methods for parsing documents and processing multimodal content
"""

import os
import time
import hashlib
import json
from typing import Dict, List, Any, Tuple, Optional
from pathlib import Path

import pandas as pd

from raganything.base import DocStatus
from raganything.parser import MineruExecutionError
from raganything.utils import (
    separate_content,
    separate_content_by_chapters,
    has_chapter_structure,
    insert_text_content,
    insert_text_content_with_multimodal_content,
    get_processor_for_type,
)
import asyncio
from lightrag.utils import compute_chunk_id, compute_mdhash_id


class ProcessorMixin:
    """ProcessorMixin class containing document processing functionality for RAGAnything"""

    @staticmethod
    def _normalize_table_text_field(value: Any, *, html_body: bool = False) -> str:
        """Return readable text for one MinerU table field."""
        if value is None:
            return ""
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return ""
            if html_body:
                from raganything.parser import HybridParser

                return HybridParser._html_to_plain_text(text)
            return text
        if isinstance(value, (list, tuple)):
            parts = []
            for item in value:
                if isinstance(item, (list, tuple)):
                    row = "\t".join(str(cell).strip() for cell in item if str(cell).strip())
                    if row:
                        parts.append(row)
                elif str(item).strip():
                    parts.append(str(item).strip())
            return "\n".join(parts)
        return str(value).strip()

    @classmethod
    def _normalize_table_content_for_ingestion(
        cls,
        file_path: str | Path,
        content_list: List[Dict[str, Any]],
        *,
        table_processing_enabled: bool,
    ) -> tuple[List[Dict[str, Any]], int]:
        """Flatten extracted Word/PDF tables when table processing is disabled.

        When multimodal table processing is disabled, tables are ordinary text
        input regardless of whether the document also contains prose.  Keep the
        earlier table-only PDF fallback when table processing is enabled so a
        PDF whose parser produced no regular text can still be ingested.  A
        table with no usable body is left untouched so an empty extraction is
        never reported as successful.
        """
        suffix = Path(file_path).suffix.lower()
        if suffix not in {".pdf", ".doc", ".docx"}:
            return content_list, 0

        has_text = any(
            isinstance(item, dict)
            and item.get("type", "text") == "text"
            and isinstance(item.get("text"), str)
            and item["text"].strip()
            for item in content_list or []
        )
        if table_processing_enabled and (suffix != ".pdf" or has_text):
            return content_list, 0

        normalized: List[Dict[str, Any]] = []
        converted = 0
        for item in content_list or []:
            if not isinstance(item, dict) or item.get("type") != "table":
                normalized.append(item)
                continue

            caption = cls._normalize_table_text_field(item.get("table_caption"))
            raw_body = item.get("table_body")
            if raw_body in (None, "", []):
                raw_body = item.get("html")
            if raw_body in (None, "", []):
                raw_body = item.get("text")
            body = cls._normalize_table_text_field(raw_body, html_body=True)
            footnote = cls._normalize_table_text_field(item.get("table_footnote"))
            if not body:
                normalized.append(item)
                continue
            table_text = "\n".join(
                part for part in (caption, body, footnote) if part
            ).strip()

            text_item: Dict[str, Any] = {
                "type": "text",
                "text": table_text,
                "page_idx": item.get("page_idx", 0),
            }
            if "bbox" in item:
                text_item["bbox"] = item["bbox"]
            normalized.append(text_item)
            converted += 1

        return normalized, converted

    def _get_parser_routing_signature(
        self, file_path: str | Path | None
    ) -> str | None:
        """Return a per-file parser route that participates in cache validity."""
        if file_path is None or self.config.parser != "hybrid":
            return None

        suffix = Path(file_path).suffix.lower()
        if suffix in {
            ".jpg",
            ".jpeg",
            ".png",
            ".bmp",
            ".tiff",
            ".tif",
            ".gif",
            ".webp",
        }:
            return "hybrid-image-pdf-mineru-ocr-text-v2"
        if suffix != ".docx":
            return None

        from raganything.parser import HybridParser

        try:
            has_text, has_visual_content = HybridParser.inspect_docx_content(
                file_path
            )
        except Exception:
            return "docx-mineru-ocr-v1"
        return (
            "docx-mineru-ocr-v1"
            if has_visual_content or not has_text
            else "docx-docling-text-v1"
        )

    def _is_hybrid_image_source(self, file_path: str | Path) -> bool:
        return self.config.parser == "hybrid" and Path(file_path).suffix.lower() in {
            ".jpg",
            ".jpeg",
            ".png",
            ".bmp",
            ".tiff",
            ".tif",
            ".gif",
            ".webp",
        }

    async def _complete_image_without_text(
        self,
        doc_id: str,
        file_path: str | Path,
        file_reference: str,
        parse_method: str | None,
        progress_callback=None,
    ) -> bool:
        """Record a Hybrid image with no OCR text as successfully completed."""
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        existing = await self.lightrag.doc_status.get_by_id(doc_id) or {}
        metadata = dict(existing.get("metadata") or {})
        metadata["completed_without_text"] = True
        await self.lightrag.doc_status.upsert(
            {
                doc_id: {
                    **existing,
                    "content_summary": "",
                    "content_length": 0,
                    "file_path": file_reference,
                    "status": DocStatus.PROCESSED.value,
                    "created_at": existing.get("created_at") or now,
                    "updated_at": now,
                    "chunks_count": 0,
                    "chunks_list": [],
                    "error_msg": None,
                    "metadata": metadata,
                    "multimodal_processed": True,
                }
            }
        )
        await self.lightrag.doc_status.index_done_callback()

        metadata_recorded = await self._record_ingestion_source_metadata(
            doc_id,
            file_path,
            file_reference,
            parse_method,
            None,
            False,
        )
        if not metadata_recorded:
            raise RuntimeError(
                f"Could not record completed image status: {file_path}"
            )

        if progress_callback:
            await progress_callback(
                current_file=str(file_path),
                current_file_stage="completed",
                current_file_stage_progress=100,
            )
        self.logger.info(
            "Image completed with no extractable OCR text: %s", file_path
        )
        return True

    @staticmethod
    def _build_source_file_fingerprint(file_path: str | Path) -> Dict[str, Any]:
        """Build a stable fingerprint used by incremental scan preflight."""
        path = Path(file_path)
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        stat = path.stat()
        return {
            "sha256": digest.hexdigest(),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }

    def _build_ingestion_config_signature(
        self,
        parse_method: str | None = None,
        split_by_character: str | None = None,
        split_by_character_only: bool = False,
        file_path: str | Path | None = None,
    ) -> Dict[str, Any]:
        """Return the settings that materially affect parsing and chunking."""
        lightrag = self.lightrag
        signature = {
            "version": 2,
            "parser": self.config.parser,
            "parse_method": parse_method or self.config.parse_method,
            "mineru_api_url": getattr(self.config, "mineru_api_url", None),
            "docling_api_url": getattr(self.config, "docling_api_url", None),
            "enable_image": self.config.enable_image_processing,
            "enable_table": self.config.enable_table_processing,
            "enable_equation": self.config.enable_equation_processing,
            "split_by_character": split_by_character,
            "split_by_character_only": bool(split_by_character_only),
            "chunk_token_size": getattr(lightrag, "chunk_token_size", None),
            "chunk_overlap_token_size": getattr(
                lightrag, "chunk_overlap_token_size", None
            ),
            "skip_entity_extraction": bool(
                getattr(lightrag, "skip_entity_extraction", False)
            ),
        }
        parser_route = self._get_parser_routing_signature(file_path)
        if parser_route is not None:
            signature["parser_route"] = parser_route
        return signature

    async def _record_ingestion_source_metadata(
        self,
        doc_id: str,
        file_path: str | Path,
        file_reference: str,
        parse_method: str | None,
        split_by_character: str | None,
        split_by_character_only: bool,
    ) -> bool:
        """Persist source identity only after a document is fully processed."""
        status = await self.lightrag.doc_status.get_by_id(doc_id)
        raw_status = status.get("status") if isinstance(status, dict) else None
        if raw_status not in {DocStatus.PROCESSED, DocStatus.PROCESSED.value}:
            return False

        metadata = dict(status.get("metadata") or {})
        source_file = self._build_source_file_fingerprint(file_path)
        source_file["relative_path"] = str(file_reference).replace("\\", "/")
        metadata["source_file"] = source_file
        metadata["ingestion_config"] = self._build_ingestion_config_signature(
            parse_method,
            split_by_character,
            split_by_character_only,
            file_path,
        )
        await self.lightrag.doc_status.upsert(
            {
                doc_id: {
                    **status,
                    "metadata": metadata,
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                }
            }
        )
        # ainsert() has already run its storage callbacks before this metadata
        # is added. Persist it explicitly so the final file in a scan is not
        # mistaken for a legacy/unindexed file on the next normal scan.
        await self.lightrag.doc_status.index_done_callback()
        return True

    def _is_tabular_file(self, file_path: Path) -> bool:
        return file_path.suffix.lower() in {".csv", ".tsv", ".xlsx", ".xls"}

    def _format_tabular_row_text(
            self,
            row: pd.Series,
            columns: list[str],
            sheet_name: str | None,
            row_number: int,
    ) -> str:
        parts: list[str] = []
        for col in columns:
            val = row.get(col, "")
            if val is None:
                continue
            if isinstance(val, float) and pd.isna(val):
                continue
            val_str = str(val).strip()
            val_str = " ".join(val_str.replace("\r", "\n").split("\n"))
            val_str = " ".join(val_str.split())
            if val_str == "" or val_str.lower() == "nan":
                continue
            parts.append(f"{col}={val_str}")

        if not parts:
            return ""

        sheet_prefix = f"{sheet_name} " if sheet_name else ""
        return f"{sheet_prefix}row={row_number} " + " | ".join(parts)

    def _parse_tabular_file_to_text_blocks(self, file_path: Path) -> List[Dict[str, Any]]:
        ext = file_path.suffix.lower()
        content_list: list[dict[str, Any]] = []

        if ext == ".csv":
            df = pd.read_csv(file_path, dtype=str, keep_default_na=False)
            sheet_map = {"sheet1": df}
        elif ext == ".tsv":
            df = pd.read_csv(file_path, sep="\t", dtype=str, keep_default_na=False)
            sheet_map = {"sheet1": df}
        elif ext == ".xlsx":
            sheet_map = pd.read_excel(
                file_path, sheet_name=None, dtype=str, engine="openpyxl"
            )
        elif ext == ".xls":
            from importlib.util import find_spec
            if find_spec("xlrd") is None:
                raise RuntimeError(
                    "读取 .xls 需要安装 xlrd（或请将文件另存为 .xlsx 后再上传）"
                )
            sheet_map = pd.read_excel(file_path, sheet_name=None, dtype=str, engine="xlrd")
        else:
            raise ValueError(f"Unsupported tabular file type: {ext}")

        for sheet_name, df in sheet_map.items():
            if df is None or df.empty:
                continue

            df = df.fillna("")
            columns = [str(c) for c in list(df.columns)]

            for idx, row in df.iterrows():
                row_text = self._format_tabular_row_text(
                    row=row,
                    columns=columns,
                    sheet_name=str(sheet_name) if sheet_name else None,
                    row_number=int(idx) + 1,
                )
                if not row_text:
                    continue
                content_list.append({"type": "text", "text": row_text})

        return content_list

    def _get_file_reference(self, file_path: str) -> str:
        """
        Get file reference based on use_full_path configuration.

        Args:
            file_path: Path to the file (can be absolute or relative)

        Returns:
            str: Full path if use_full_path is True, otherwise basename
        """
        if self.config.use_full_path:
            return str(file_path)
        else:
            return os.path.basename(file_path)

    def _generate_cache_key(
            self, file_path: Path, parse_method: str = None, **kwargs
    ) -> str:
        """
        Generate cache key based on file path and parsing configuration

        Args:
            file_path: Path to the file
            parse_method: Parse method used
            **kwargs: Additional parser parameters

        Returns:
            str: Cache key for the file and configuration
        """

        # Get file modification time
        mtime = file_path.stat().st_mtime

        # Create configuration dict for cache key
        config_dict = {
            "file_path": str(file_path.absolute()),
            "mtime": mtime,
            "sha256": self._build_source_file_fingerprint(file_path)["sha256"],
            "parser": self.config.parser,
            "parse_method": parse_method or self.config.parse_method,
            "mineru_api_url": getattr(self.config, "mineru_api_url", None),
            "docling_api_url": getattr(self.config, "docling_api_url", None),
        }
        parser_route = self._get_parser_routing_signature(file_path)
        if parser_route is not None:
            config_dict["parser_route"] = parser_route

        # Add relevant kwargs to config
        relevant_kwargs = {
            k: v
            for k, v in kwargs.items()
            if k
               in [
                   "lang",
                   "device",
                   "start_page",
                   "end_page",
                   "formula",
                   "table",
                   "backend",
                   "source",
               ]
        }
        config_dict.update(relevant_kwargs)

        # Generate hash from config
        config_str = json.dumps(config_dict, sort_keys=True)
        cache_key = hashlib.md5(config_str.encode()).hexdigest()

        return cache_key

    def _generate_content_based_doc_id(self, content_list: List[Dict[str, Any]]) -> str:
        """
        Generate doc_id based on document content

        Args:
            content_list: Parsed content list

        Returns:
            str: Content-based document ID with doc- prefix
        """
        from lightrag.utils import compute_mdhash_id

        # Extract key content for ID generation
        content_hash_data = []

        for item in content_list:
            if isinstance(item, dict):
                # For text content, use the text
                if item.get("type") == "text" and item.get("text"):
                    content_hash_data.append(item["text"].strip())
                # For other content types, use key identifiers
                elif item.get("type") == "image" and item.get("img_path"):
                    content_hash_data.append(f"image:{item['img_path']}")
                elif item.get("type") == "table" and item.get("table_body"):
                    content_hash_data.append(f"table:{item['table_body']}")
                elif item.get("type") == "equation" and item.get("text"):
                    content_hash_data.append(f"equation:{item['text']}")
                else:
                    # For other types, use string representation
                    content_hash_data.append(str(item))

        # Create a content signature
        content_signature = "\n".join(content_hash_data)

        # Generate doc_id from content
        doc_id = compute_mdhash_id(content_signature, prefix="doc-")

        return doc_id

    @staticmethod
    def _scope_doc_id_to_file_name(
        content_based_doc_id: str, file_reference: str
    ) -> str:
        """Keep identical content under different file names independent."""
        normalized_name = Path(
            str(file_reference).replace("\\", "/")
        ).name.casefold()
        return compute_mdhash_id(
            f"{normalized_name}\0{content_based_doc_id}", prefix="doc-"
        )

    def _get_mineru_output_path(self, file_path: Path, output_dir: str, parse_method: str) -> Optional[Path]:
        """Get the path to MinerU output JSON file if it exists."""
        file_stem = file_path.stem

        # Try to find the output JSON file
        base_output_dir = Path(output_dir)
        method_dir = parse_method if parse_method else "auto"

        # Check common locations
        candidates = [
            base_output_dir / file_stem / method_dir / f"{file_stem}_content_list.json",
            base_output_dir / file_stem / "hybrid_auto" / f"{file_stem}_content_list.json",
            base_output_dir / file_stem / f"{file_stem}_content_list.json",
        ]

        for candidate in candidates:
            if candidate.exists():
                return candidate

        return None

    async def _get_cached_result(
            self, cache_key: str, file_path: Path, parse_method: str = None, **kwargs
    ) -> tuple[List[Dict[str, Any]], str] | None:
        """
        Get cached parsing result if available and valid

        Args:
            cache_key: Cache key to look up
            file_path: Path to the file for mtime check
            parse_method: Parse method used
            **kwargs: Additional parser parameters

        Returns:
            tuple[List[Dict[str, Any]], str] | None: (content_list, doc_id) or None if not found/invalid
        """
        if not hasattr(self, "parse_cache") or self.parse_cache is None:
            self.logger.debug(f"Parse cache not initialized, skipping cache check for: {file_path}")
            return None

        try:
            self.logger.debug(f"Looking up cache key: {cache_key[:16]}... in parse_cache")
            cached_data = await self.parse_cache.get_by_id(cache_key)
            if not cached_data:
                self.logger.debug(f"Cache key not found in parse_cache for: {file_path}")
                return None

            self.logger.debug(f"Cache key found, validating...")

            # Check file modification time
            current_mtime = file_path.stat().st_mtime
            cached_mtime = cached_data.get("mtime", 0)

            if current_mtime != cached_mtime:
                self.logger.debug(f"Cache invalid - file modified: {cache_key}")
                return None

            # Check parsing configuration
            cached_config = cached_data.get("parse_config", {})
            current_config = {
                "parser": self.config.parser,
                "parse_method": parse_method or self.config.parse_method,
            }
            parser_route = self._get_parser_routing_signature(file_path)
            if parser_route is not None:
                current_config["parser_route"] = parser_route

            # Add relevant kwargs to current config
            relevant_kwargs = {
                k: v
                for k, v in kwargs.items()
                if k
                   in [
                       "lang",
                       "device",
                       "start_page",
                       "end_page",
                       "formula",
                       "table",
                       "backend",
                       "source",
                   ]
            }
            current_config.update(relevant_kwargs)

            if cached_config != current_config:
                self.logger.debug(f"Cache invalid - config changed: {cache_key}")
                return None

            content_list = cached_data.get("content_list", [])
            doc_id = cached_data.get("doc_id")

            if content_list and doc_id:
                self.logger.debug(
                    f"Found valid cached parsing result for key: {cache_key}"
                )
                return content_list, doc_id
            else:
                self.logger.debug(
                    f"Cache incomplete - missing content or doc_id: {cache_key}"
                )
                return None

        except Exception as e:
            self.logger.warning(f"Error accessing parse cache: {e}")

        return None

    async def _store_cached_result(
            self,
            cache_key: str,
            content_list: List[Dict[str, Any]],
            doc_id: str,
            file_path: Path,
            parse_method: str = None,
            **kwargs,
    ) -> None:
        """
        Store parsing result in cache

        Args:
            cache_key: Cache key to store under
            content_list: Content list to cache
            doc_id: Content-based document ID
            file_path: Path to the file for mtime storage
            parse_method: Parse method used
            **kwargs: Additional parser parameters
        """
        if not hasattr(self, "parse_cache") or self.parse_cache is None:
            return

        try:
            # Get file modification time
            file_mtime = file_path.stat().st_mtime

            # Create parsing configuration
            parse_config = {
                "parser": self.config.parser,
                "parse_method": parse_method or self.config.parse_method,
            }
            parser_route = self._get_parser_routing_signature(file_path)
            if parser_route is not None:
                parse_config["parser_route"] = parser_route

            # Add relevant kwargs to config
            relevant_kwargs = {
                k: v
                for k, v in kwargs.items()
                if k
                   in [
                       "lang",
                       "device",
                       "start_page",
                       "end_page",
                       "formula",
                       "table",
                       "backend",
                       "source",
                   ]
            }
            parse_config.update(relevant_kwargs)

            cache_data = {
                cache_key: {
                    "content_list": content_list,
                    "doc_id": doc_id,
                    "mtime": file_mtime,
                    "sha256": self._build_source_file_fingerprint(file_path)[
                        "sha256"
                    ],
                    "parse_config": parse_config,
                    "cached_at": time.time(),
                    "cache_version": "1.0",
                }
            }
            await self.parse_cache.upsert(cache_data)
            # Ensure data is persisted to disk
            await self.parse_cache.index_done_callback()
            self.logger.info(f"Stored parsing result in cache: {cache_key}")
        except Exception as e:
            self.logger.warning(f"Error storing to parse cache: {e}")

    async def parse_document(
            self,
            file_path: str,
            output_dir: str = None,
            parse_method: str = None,
            display_stats: bool = None,
            progress_callback=None,  # Optional callback for parsing progress updates
            **kwargs,
    ) -> tuple[List[Dict[str, Any]], str]:
        """
        Parse document with caching support

        Args:
            file_path: Path to the file to parse
            output_dir: Output directory (defaults to config.parser_output_dir)
            parse_method: Parse method (defaults to config.parse_method)
            display_stats: Whether to display content statistics (defaults to config.display_content_stats)
            progress_callback: Optional callback for parsing progress updates (parsing_completed, parsing_total, current_file, current_file_stage, current_file_stage_progress)
            **kwargs: Additional parameters for parser (e.g., lang, device, start_page, end_page, formula, table, backend, source)

        Returns:
            tuple[List[Dict[str, Any]], str]: (content_list, doc_id)
        """
        # Use config defaults if not provided
        if output_dir is None:
            output_dir = self.config.parser_output_dir
        if parse_method is None:
            parse_method = self.config.parse_method
        if display_stats is None:
            display_stats = self.config.display_content_stats

        self.logger.info(f"Starting document parsing: {file_path}")

        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        # Generate cache key based on file and configuration
        cache_key = self._generate_cache_key(file_path, parse_method, **kwargs)
        self.logger.debug(f"Generated cache key: {cache_key[:16]}... for file: {file_path}")

        # Check cache first
        self.logger.info(f"Checking parse cache for: {file_path}")
        cached_result = await self._get_cached_result(
            cache_key, file_path, parse_method, **kwargs
        )
        if cached_result is not None:
            content_list, doc_id = cached_result
            self.logger.warning(
                f"⚠️ CACHE HIT: Using cached parsing result for: {file_path} (this should not happen in force scan)")
            if display_stats:
                self.logger.info(
                    f"* Total blocks in cached content_list: {len(content_list)}"
                )
            return content_list, doc_id

        # Only the validated parse cache may bypass parsing.  Raw parser output
        # files do not carry a reliable source fingerprint/config signature and
        # can therefore be stale after a file or parser-setting change.
        self.logger.info(f"✓ CACHE MISS: No cached result found, proceeding with actual parsing for: {file_path}")

        # Choose appropriate parsing method based on file extension
        ext = file_path.suffix.lower()

        # Background task to poll and apply progress updates during parsing
        progress_poll_task = None

        try:
            # Use instance's doc_parser if available (supports custom parsers like HybridParser)
            # Otherwise fall back to creating parser based on config
            if hasattr(self, 'doc_parser') and self.doc_parser is not None:
                doc_parser = self.doc_parser
                self.logger.info(
                    f"Using instance doc_parser (type: {type(doc_parser).__name__}) with method: {parse_method}"
                )
            else:
                # Fallback to creating parser based on config
                if self.config.parser == "docling":
                    from raganything.parser import DoclingParser
                    doc_parser = DoclingParser()
                elif self.config.parser == "hybrid":
                    from raganything.parser import HybridParser
                    doc_parser = HybridParser()
                else:
                    from raganything.parser import MineruParser
                    doc_parser = MineruParser()
                self.logger.info(
                    f"Using {self.config.parser} parser with method: {parse_method}"
                )

            # Inject MinerU API URL from config if set
            if self.config.mineru_api_url and "api_url" not in kwargs:
                kwargs["api_url"] = self.config.mineru_api_url

            # Inject Docling API URL from config if set
            if self.config.docling_api_url and "docling_api_url" not in kwargs:
                kwargs["docling_api_url"] = self.config.docling_api_url

            # Report parsing start progress (10% = 0% within parsing stage)
            if progress_callback:
                await progress_callback(
                    current_file=str(file_path),
                    current_file_stage="parsing",
                    current_file_stage_progress=10,  # Start parsing (0% within parsing)
                )

            # Create progress reporting task based on parser type
            # - MinerU: polls _progress_updates_store for real-time stage progress
            # - Docling: simulates gradual progress (no real-time output from subprocess.run)
            # - HybridParser: routes to MinerU or Docling by file extension
            _docling_exts = {".html", ".htm", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}
            _is_docling_file = type(doc_parser).__name__ == "DoclingParser" or (
                    type(doc_parser).__name__ == "HybridParser" and ext in _docling_exts
            )

            if progress_callback and not _is_docling_file:
                async def poll_progress():
                    """Poll MinerU progress updates and apply them in real-time.

                    Falls back to simulation if no real updates arrive for 10 seconds,
                    which happens when MinerU uses a remote API (--api-url) and the
                    server handles processing without producing tqdm stdout.
                    """
                    last_update_count = 0
                    last_real_update_time = asyncio.get_event_loop().time()
                    simulated_progress = None  # None = not simulating yet
                    STARVE_TIMEOUT = 10.0  # seconds without real updates before simulating
                    try:
                        while True:
                            now = asyncio.get_event_loop().time()
                            updates = getattr(type(doc_parser), '_progress_updates_store', {}).get(str(file_path), [])
                            if len(updates) > last_update_count:
                                # Real updates arrived — stop simulation if active
                                last_real_update_time = now
                                simulated_progress = None
                                for update in updates[last_update_count:]:
                                    await progress_callback(**update)
                                last_update_count = len(updates)
                            else:
                                # No new real updates — check if we should simulate
                                elapsed_since_real = now - last_real_update_time
                                if elapsed_since_real >= STARVE_TIMEOUT:
                                    if simulated_progress is None:
                                        # Start simulation from 15% (or current parsing progress if known)
                                        simulated_progress = 15.0
                                    if simulated_progress < 38.0:
                                        simulated_progress += 1.0
                                        simulated_progress = min(simulated_progress, 38.0)
                                        await progress_callback(
                                            current_file=str(file_path),
                                            current_file_stage="parsing",
                                            current_file_stage_progress=simulated_progress,
                                        )
                            await asyncio.sleep(0.5 if simulated_progress is None else 1.0)
                    except asyncio.CancelledError:
                        # Apply any remaining updates before exiting
                        updates = getattr(type(doc_parser), '_progress_updates_store', {}).pop(str(file_path), [])
                        remaining = updates[last_update_count:]
                        if remaining:
                            for update in remaining:
                                await progress_callback(**update)
                            self.logger.debug(f"Delivered {len(remaining)} remaining updates from cancellation handler")
                        raise

                progress_poll_task = asyncio.create_task(poll_progress())
            elif progress_callback and _is_docling_file:
                # Docling uses subprocess.run() (blocking) with no real-time output,
                # so we simulate gradual parsing progress (10% → 35%) to avoid a stuck progress bar
                async def simulate_docling_progress():
                    """Simulate gradual progress for Docling parser which has no real-time feedback"""
                    simulated_progress = 15.0
                    try:
                        while True:
                            if simulated_progress < 38.0:
                                simulated_progress += 1.0
                                simulated_progress = min(simulated_progress, 38.0)
                                await progress_callback(
                                    current_file=str(file_path),
                                    current_file_stage="parsing",
                                    current_file_stage_progress=simulated_progress,
                                )
                            await asyncio.sleep(1.0)
                    except asyncio.CancelledError:
                        raise

                progress_poll_task = asyncio.create_task(simulate_docling_progress())

            if self._is_tabular_file(file_path):
                self.logger.info("Detected tabular file, extracting rows directly...")
                content_list = await asyncio.to_thread(
                    self._parse_tabular_file_to_text_blocks, file_path
                )
            elif ext in [".pdf"]:
                self.logger.info("Detected PDF file, using parser for PDF...")
                _is_mineru = type(doc_parser).__name__ == "MineruParser"
                parse_kwargs = {'current_file': str(file_path)} if _is_mineru else {}
                content_list = await asyncio.to_thread(
                    doc_parser.parse_pdf,
                    pdf_path=file_path,
                    output_dir=output_dir,
                    method=parse_method,
                    **parse_kwargs,
                    **kwargs,
                )
            elif ext in [
                ".jpg",
                ".jpeg",
                ".png",
                ".bmp",
                ".tiff",
                ".tif",
                ".gif",
                ".webp",
            ]:
                self.logger.info("Detected image file, using parser for images...")
                # Use the selected parser's image parsing capability
                _is_mineru = type(doc_parser).__name__ == "MineruParser"
                if hasattr(doc_parser, "parse_image"):
                    parse_kwargs = {'current_file': str(file_path)} if _is_mineru else {}
                    content_list = await asyncio.to_thread(
                        doc_parser.parse_image,
                        image_path=file_path,
                        output_dir=output_dir,
                        **parse_kwargs,
                        **kwargs,
                    )
                else:
                    # Fallback to MinerU for image parsing if current parser doesn't support it
                    self.logger.warning(
                        f"{self.config.parser} parser doesn't support image parsing, falling back to MinerU"
                    )
                    from raganything.parser import MineruParser
                    content_list = MineruParser().parse_image(
                        image_path=file_path, output_dir=output_dir, **kwargs
                    )
            elif ext in [
                ".doc",
                ".docx",
                ".ppt",
                ".pptx",
                ".xls",
                ".xlsx",
                ".html",
                ".htm",
                ".xhtml",
            ]:
                self.logger.info(
                    "Detected Office or HTML document, using parser for Office/HTML..."
                )
                _is_mineru = type(doc_parser).__name__ == "MineruParser"
                parse_kwargs = {'current_file': str(file_path)} if _is_mineru else {}
                content_list = await asyncio.to_thread(
                    doc_parser.parse_office_doc,
                    doc_path=file_path,
                    output_dir=output_dir,
                    **parse_kwargs,
                    **kwargs,
                )
            else:
                # For other or unknown formats, use generic parser
                self.logger.info(
                    f"Using generic parser for {ext} file (method={parse_method})..."
                )
                _is_mineru = type(doc_parser).__name__ == "MineruParser"
                parse_kwargs = {'current_file': str(file_path)} if _is_mineru else {}
                content_list = await asyncio.to_thread(
                    doc_parser.parse_document,
                    file_path=file_path,
                    method=parse_method,
                    output_dir=output_dir,
                    **parse_kwargs,
                    **kwargs,
                )
        except MineruExecutionError as e:
            self.logger.error(f"Mineru command failed: {e}")
            raise
        except Exception as e:
            self.logger.error(
                f"Error during parsing with {self.config.parser} parser: {str(e)}"
            )
            raise
        finally:
            # Cancel progress polling/simulation task after parsing completes or on error
            if progress_poll_task:
                # Small delay to ensure any final progress updates are added to the store
                # before we cancel the polling task and retrieve remaining updates
                # The polling interval is 0.5s, so we wait 0.6s to ensure at least one poll cycle
                await asyncio.sleep(0.6)  # 600ms to allow parser to add final_update and polling task to read it
                progress_poll_task.cancel()
                try:
                    await progress_poll_task
                except asyncio.CancelledError:
                    pass  # Expected

            # For Docling/simulated progress, report parsing complete (40%) explicitly
            # since there's no final_update from the parser like MinerU has
            if progress_callback and _is_docling_file:
                await progress_callback(
                    current_file=str(file_path),
                    current_file_stage="parsing",
                    current_file_stage_progress=40,
                    parsing_stage="completed",
                    parsing_stage_progress=100.0,
                    parsing_cumulative_progress=100.0,
                )

        # Note: For MinerU, the final parsing progress update (40%) is delivered
        # by the polling task's cancellation handler, which retrieves the
        # final_update from MineruParser._progress_updates_store.
        # For Docling, it's reported explicitly above after the simulation task is cancelled.

        msg = f"Parsing {file_path} complete! Extracted {len(content_list)} content blocks"
        self.logger.info(msg)

        if len(content_list) == 0:
            if self._is_hybrid_image_source(file_path):
                return [], compute_mdhash_id(
                    "hybrid-image-completed-without-text-v1", prefix="doc-"
                )
            raise ValueError("Parsing failed: No content was extracted")

        # Generate doc_id based on content
        doc_id = self._generate_content_based_doc_id(content_list)

        # Store result in cache
        await self._store_cached_result(
            cache_key, content_list, doc_id, file_path, parse_method, **kwargs
        )

        # Display content statistics if requested
        if display_stats:
            self.logger.info("\nContent Information:")
            self.logger.info(f"* Total blocks in content_list: {len(content_list)}")

            # Count elements by type
            block_types: Dict[str, int] = {}
            for block in content_list:
                if isinstance(block, dict):
                    block_type = block.get("type", "unknown")
                    if isinstance(block_type, str):
                        block_types[block_type] = block_types.get(block_type, 0) + 1

            self.logger.info("* Content block types:")
            for block_type, count in block_types.items():
                self.logger.info(f"  - {block_type}: {count}")

        return content_list, doc_id

    async def _process_multimodal_content(
            self,
            multimodal_items: List[Dict[str, Any]],
            file_path: str,
            doc_id: str,
            pipeline_status: Optional[Any] = None,
            pipeline_status_lock: Optional[Any] = None,
            progress_callback=None,  # Optional callback for progress updates
            progress_start: int = 70,  # Start progress percentage for multimodal stage
            progress_end: int = 90,  # End progress percentage for multimodal stage
    ):
        """
        Process multimodal content (using specialized processors)

        Args:
            multimodal_items: List of multimodal items
            file_path: File path (for reference)
            doc_id: Document ID for proper chunk association
            pipeline_status: Pipeline status object
            pipeline_status_lock: Pipeline status lock
            progress_callback: Optional callback for progress updates (completed, total)
            progress_start: Start progress percentage for multimodal stage (default 70%)
            progress_end: End progress percentage for multimodal stage (default 90%)
        """

        if not multimodal_items:
            self.logger.debug("No multimodal content to process")
            return

        # Check multimodal processing status - handle LightRAG's early DocStatus.PROCESSED marking
        try:
            existing_doc_status = await self.lightrag.doc_status.get_by_id(doc_id)
            if existing_doc_status:
                # Check if multimodal content is already processed
                multimodal_processed = existing_doc_status.get(
                    "multimodal_processed", False
                )

                if multimodal_processed:
                    self.logger.info(
                        f"Document {doc_id} multimodal content is already processed"
                    )
                    return

                # Even if status is DocStatus.PROCESSED (text processing done),
                # we still need to process multimodal content if not yet done
                doc_status = existing_doc_status.get("status", "")
                if doc_status == DocStatus.PROCESSED and not multimodal_processed:
                    self.logger.info(
                        f"Document {doc_id} text processing is complete, but multimodal content still needs processing"
                    )
                    # Continue with multimodal processing
                elif doc_status == DocStatus.PROCESSED and multimodal_processed:
                    self.logger.info(
                        f"Document {doc_id} is fully processed (text + multimodal)"
                    )
                    return

        except Exception as e:
            self.logger.debug(f"Error checking document status for {doc_id}: {e}")
            # Continue with processing if cache check fails

        # Use ProcessorMixin's own batch processing that can handle multiple content types
        log_message = "Starting multimodal content processing..."
        self.logger.info(log_message)
        if pipeline_status_lock and pipeline_status:
            async with pipeline_status_lock:
                pipeline_status["latest_message"] = log_message
                pipeline_status["history_messages"].append(log_message)

        try:
            # Ensure LightRAG is initialized
            await self._ensure_lightrag_initialized()

            await self._process_multimodal_content_batch_type_aware(
                multimodal_items=multimodal_items,
                file_path=file_path,
                doc_id=doc_id,
                progress_callback=progress_callback,
                progress_start=progress_start,
                progress_end=progress_end,
            )

            # Mark multimodal content as processed and update final status
            await self._mark_multimodal_processing_complete(doc_id)

            log_message = "Multimodal content processing complete"
            self.logger.info(log_message)
            if pipeline_status_lock and pipeline_status:
                async with pipeline_status_lock:
                    pipeline_status["latest_message"] = log_message
                    pipeline_status["history_messages"].append(log_message)

        except Exception as e:
            self.logger.error(f"Error in multimodal processing: {e}")
            # Fallback to individual processing if batch processing fails
            self.logger.warning("Falling back to individual multimodal processing")
            await self._process_multimodal_content_individual(
                multimodal_items, file_path, doc_id
            )

            # Mark multimodal content as processed even after fallback
            await self._mark_multimodal_processing_complete(doc_id)

    async def _process_multimodal_content_individual(
            self, multimodal_items: List[Dict[str, Any]], file_path: str, doc_id: str
    ):
        """
        Process multimodal content individually (fallback method)

        Args:
            multimodal_items: List of multimodal items
            file_path: File path (for reference)
            doc_id: Document ID for proper chunk association
        """
        # Use full path or basename based on config
        file_name = self._get_file_reference(file_path)

        # Collect all chunk results for batch processing (similar to text content processing)
        all_chunk_results = []
        multimodal_chunk_ids = []

        # Get current text chunks count to set proper order indexes for multimodal chunks
        existing_doc_status = await self.lightrag.doc_status.get_by_id(doc_id)
        existing_chunks_count = (
            existing_doc_status.get("chunks_count", 0) if existing_doc_status else 0
        )

        for i, item in enumerate(multimodal_items):
            try:
                content_type = item.get("type", "unknown")
                self.logger.info(
                    f"Processing item {i + 1}/{len(multimodal_items)}: {content_type} content"
                )

                # Select appropriate processor
                processor = get_processor_for_type(self.modal_processors, content_type)

                if processor:
                    # Prepare item info for context extraction
                    item_info = {
                        "page_idx": item.get("page_idx", 0),
                        "index": i,
                        "type": content_type,
                    }

                    # Process content and get chunk results instead of immediately merging
                    (
                        enhanced_caption,
                        entity_info,
                        chunk_results,
                    ) = await processor.process_multimodal_content(
                        modal_content=item,
                        content_type=content_type,
                        file_path=file_name,
                        item_info=item_info,  # Pass item info for context extraction
                        batch_mode=True,
                        doc_id=doc_id,  # Pass doc_id for proper association
                        chunk_order_index=existing_chunks_count
                                          + i,  # Proper order index
                    )

                    # Collect chunk results for batch processing
                    all_chunk_results.extend(chunk_results)

                    # Extract chunk ID from the entity_info (actual chunk_id created by processor)
                    if entity_info and "chunk_id" in entity_info:
                        chunk_id = entity_info["chunk_id"]
                        multimodal_chunk_ids.append(chunk_id)

                    self.logger.info(
                        f"{content_type} processing complete: {entity_info.get('entity_name', 'Unknown')}"
                    )
                else:
                    self.logger.warning(
                        f"No suitable processor found for {content_type} type content"
                    )

            except Exception as e:
                self.logger.error(f"Error processing multimodal content: {str(e)}")
                self.logger.debug("Exception details:", exc_info=True)
                continue

        # Update doc_status to include multimodal chunks in the standard chunks_list
        if multimodal_chunk_ids:
            try:
                # Get current document status
                current_doc_status = await self.lightrag.doc_status.get_by_id(doc_id)

                if current_doc_status:
                    existing_chunks_list = current_doc_status.get("chunks_list", [])
                    existing_chunks_count = current_doc_status.get("chunks_count", 0)

                    # Add multimodal chunks to the standard chunks_list
                    updated_chunks_list = existing_chunks_list + multimodal_chunk_ids
                    updated_chunks_count = existing_chunks_count + len(
                        multimodal_chunk_ids
                    )

                    # Update document status with integrated chunk list
                    await self.lightrag.doc_status.upsert(
                        {
                            doc_id: {
                                **current_doc_status,  # Keep existing fields
                                "chunks_list": updated_chunks_list,  # Integrated chunks list
                                "chunks_count": updated_chunks_count,  # Updated total count
                                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                            }
                        }
                    )

                    # Ensure doc_status update is persisted to disk
                    await self.lightrag.doc_status.index_done_callback()

                    self.logger.info(
                        f"Updated doc_status with {len(multimodal_chunk_ids)} multimodal chunks integrated into chunks_list"
                    )

            except Exception as e:
                self.logger.warning(
                    f"Error updating doc_status with multimodal chunks: {e}"
                )

        # Batch merge all multimodal content results (similar to text content processing)
        if all_chunk_results:
            if getattr(self.lightrag, "skip_entity_extraction", False):
                self.logger.info(
                    f"Skipping entity extraction for individual multimodal content (chunk-only mode): {file_name}")
                await self.lightrag._insert_done()
            else:
                from lightrag.operate import merge_nodes_and_edges
                from lightrag.kg.shared_storage import (
                    get_namespace_data,
                    get_pipeline_status_lock,
                )

                # Get pipeline status and lock from shared storage
                pipeline_status = await get_namespace_data("pipeline_status")
                pipeline_status_lock = get_pipeline_status_lock()

                await merge_nodes_and_edges(
                    chunk_results=all_chunk_results,
                    knowledge_graph_inst=self.lightrag.chunk_entity_relation_graph,
                    entity_vdb=self.lightrag.entities_vdb,
                    relationships_vdb=self.lightrag.relationships_vdb,
                    global_config=self.lightrag.__dict__,
                    full_entities_storage=self.lightrag.full_entities,
                    full_relations_storage=self.lightrag.full_relations,
                    doc_id=doc_id,
                    pipeline_status=pipeline_status,
                    pipeline_status_lock=pipeline_status_lock,
                    llm_response_cache=self.lightrag.llm_response_cache,
                    current_file_number=1,
                    total_files=1,
                    file_path=file_name,
                )

                await self.lightrag._insert_done()

        self.logger.info("Individual multimodal content processing complete")

        # Mark multimodal content as processed
        await self._mark_multimodal_processing_complete(doc_id)

    async def _process_multimodal_content_batch_type_aware(
            self,
            multimodal_items: List[Dict[str, Any]],
            file_path: str,
            doc_id: str,
            progress_callback=None,  # Optional callback for progress updates
            progress_start: int = 70,  # Start progress percentage for multimodal stage
            progress_end: int = 90,  # End progress percentage for multimodal stage
    ):
        """
        Type-aware batch processing that selects correct processors based on content type.
        This is the corrected implementation that handles different modality types properly.

        Args:
            multimodal_items: List of multimodal items with different types
            file_path: File path for citation
            doc_id: Document ID for proper association
            progress_callback: Optional callback for progress updates (completed, total, file_path)
            progress_start: Start progress percentage for multimodal stage (default 70%)
            progress_end: End progress percentage for multimodal stage (default 90%)
        """
        if not multimodal_items:
            self.logger.debug("No multimodal content to process")
            return

        # Get existing chunks count for proper order indexing
        try:
            existing_doc_status = await self.lightrag.doc_status.get_by_id(doc_id)
            existing_chunks_count = (
                existing_doc_status.get("chunks_count", 0) if existing_doc_status else 0
            )
        except Exception:
            existing_chunks_count = 0

        # Use LightRAG's concurrency control
        semaphore = asyncio.Semaphore(getattr(self.lightrag, "max_parallel_insert", 2))

        # Progress tracking variables
        total_items = len(multimodal_items)
        completed_count = 0
        progress_lock = asyncio.Lock()

        # Log processing start
        self.logger.info(f"Starting to process {total_items} multimodal content items")

        # Initialize multimodal progress (use progress_start for proper range)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_start,  # Start multimodal stage (e.g., 70%)
                multimodal_completed=0,
                multimodal_total=total_items,
            )

        # Stage 1: Concurrent generation of descriptions using correct processors for each type
        started_count = 0  # Items that started processing (before VLM call)

        async def process_single_item_with_correct_processor(
                item: Dict[str, Any], index: int, file_path: str
        ):
            """Process single item using the correct processor for its type"""
            nonlocal completed_count, started_count
            async with semaphore:
                try:
                    content_type = item.get("type", "unknown")

                    # Select the correct processor based on content type
                    processor = get_processor_for_type(
                        self.modal_processors, content_type
                    )

                    if not processor:
                        self.logger.warning(
                            f"No processor found for type: {content_type}"
                        )
                        return None

                    item_info = {
                        "page_idx": item.get("page_idx", 0),
                        "index": index,
                        "type": content_type,
                    }

                    # Report progress BEFORE the VLM call (shows "working on it")
                    async with progress_lock:
                        started_count += 1
                        internal_started = (started_count / total_items) * 100 if total_items > 0 else 100
                        multimodal_stage_started = progress_start + (internal_started / 100) * (
                                    progress_end - progress_start)
                        if progress_callback:
                            await progress_callback(
                                current_file=file_path,
                                current_file_stage="multimodal",
                                current_file_stage_progress=multimodal_stage_started,
                                multimodal_completed=started_count,
                                multimodal_total=total_items,
                            )

                    # Call the correct processor's description generation method
                    (
                        description,
                        entity_info,
                    ) = await processor.generate_description_only(
                        modal_content=item,
                        content_type=content_type,
                        item_info=item_info,
                        entity_name=None,  # Let LLM auto-generate
                    )

                    # Update progress (non-blocking)
                    async with progress_lock:
                        completed_count += 1
                        # Calculate multimodal stage progress (map to progress_start-progress_end range)
                        internal_progress = (completed_count / total_items) * 100 if total_items > 0 else 100
                        multimodal_stage_progress = progress_start + (internal_progress / 100) * (
                                    progress_end - progress_start)

                        # Call external progress callback if provided
                        if progress_callback:
                            await progress_callback(
                                current_file=file_path,
                                current_file_stage="multimodal",
                                current_file_stage_progress=multimodal_stage_progress,
                                multimodal_completed=completed_count,
                                multimodal_total=total_items,
                            )

                        if (
                                completed_count % max(1, total_items // 10) == 0
                                or completed_count == total_items
                        ):
                            progress_percent = (completed_count / total_items) * 100
                            self.logger.info(
                                f"Multimodal chunk generation progress: {completed_count}/{total_items} ({progress_percent:.1f}%)"
                            )

                    return {
                        "index": index,
                        "content_type": content_type,
                        "description": description,
                        "entity_info": entity_info,
                        "original_item": item,
                        "item_info": item_info,
                        "chunk_order_index": existing_chunks_count + index,
                        "processor": processor,  # Keep reference to the processor used
                        "file_path": file_path,  # Add file_path to the result
                    }

                except Exception as e:
                    # Update progress even on error (non-blocking)
                    async with progress_lock:
                        completed_count += 1
                        # Calculate multimodal stage progress (map to progress_start-progress_end range)
                        internal_progress = (completed_count / total_items) * 100 if total_items > 0 else 100
                        multimodal_stage_progress = progress_start + (internal_progress / 100) * (
                                    progress_end - progress_start)

                        # Call external progress callback if provided
                        if progress_callback:
                            await progress_callback(
                                current_file=file_path,
                                current_file_stage="multimodal",
                                current_file_stage_progress=multimodal_stage_progress,
                                multimodal_completed=completed_count,
                                multimodal_total=total_items,
                            )

                        if (
                                completed_count % max(1, total_items // 10) == 0
                                or completed_count == total_items
                        ):
                            progress_percent = (completed_count / total_items) * 100
                            self.logger.info(
                                f"Multimodal chunk generation progress: {completed_count}/{total_items} ({progress_percent:.1f}%)"
                            )

                    self.logger.error(
                        f"Error generating description for {content_type} item {index}: {e}"
                    )
                    return None

        # Process all items concurrently with correct processors
        tasks = [
            asyncio.create_task(
                process_single_item_with_correct_processor(item, i, file_path)
            )
            for i, item in enumerate(multimodal_items)
        ]

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Filter successful results
        multimodal_data_list = []
        for result in results:
            if isinstance(result, Exception):
                self.logger.error(f"Task failed: {result}")
                continue
            if result is not None:
                multimodal_data_list.append(result)

        if not multimodal_data_list:
            self.logger.warning("No valid multimodal descriptions generated")
            # Report completion even when no valid multimodal data was generated
            # to avoid the progress bar getting stuck at the multimodal stage
            if progress_callback:
                await progress_callback(
                    current_file=file_path,
                    current_file_stage="completed",
                    current_file_stage_progress=100,
                )
            return

        self.logger.info(
            f"Generated descriptions for {len(multimodal_data_list)}/{len(multimodal_items)} multimodal items using correct processors"
        )

        # Report transition progress (VLM descriptions done, preparing for entity extraction)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_end,
                multimodal_completed=total_items,
                multimodal_total=total_items,
            )

        # Stage 2: Convert to LightRAG chunks format
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_end + (100 - progress_end) * 0.05,
            )
        lightrag_chunks = self._convert_to_lightrag_chunks_type_aware(
            multimodal_data_list, file_path, doc_id
        )

        # Stage 3: Store chunks to LightRAG storage (includes embedding call in chunks_vdb.upsert)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_end + (100 - progress_end) * 0.1,
            )
        await self._store_chunks_to_lightrag_storage_type_aware(lightrag_chunks)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_end + (100 - progress_end) * 0.4,
            )

        # Stage 3.5: Store multimodal main entities to entities_vdb and full_entities (includes embedding call)
        if not getattr(self.lightrag, "skip_entity_extraction", False):
            if progress_callback:
                await progress_callback(
                    current_file=file_path,
                    current_file_stage="multimodal",
                    current_file_stage_progress=progress_end + (100 - progress_end) * 0.45,
                )
            await self._store_multimodal_main_entities(
                multimodal_data_list, lightrag_chunks, file_path, doc_id
            )
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_end + (100 - progress_end) * 0.7,
            )

        # Track chunk IDs for doc_status update
        chunk_ids = list(lightrag_chunks.keys())

        # Stage 7: Update doc_status with integrated chunks_list
        await self._update_doc_status_with_chunks_type_aware(doc_id, chunk_ids)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="multimodal",
                current_file_stage_progress=progress_end + (100 - progress_end) * 0.9,
            )

        if getattr(self.lightrag, "skip_entity_extraction", False):
            self.logger.info(f"Skipping entity extraction for multimodal content (chunk-only mode): {file_path}")
            await self.lightrag._insert_done()
        else:
            # Stage 4: Extract phase - report extract stage start (90%)
            if progress_callback:
                await progress_callback(
                    current_file=file_path,
                    current_file_stage="extract",
                    current_file_stage_progress=90,  # Start extract stage (90%)
                )

            # Stage 4: Use LightRAG's batch entity relation extraction
            chunk_results = await self._batch_extract_entities_lightrag_style_type_aware(
                lightrag_chunks
            )

            # Stage 5: Add belongs_to relations (multimodal-specific)
            enhanced_chunk_results = await self._batch_add_belongs_to_relations_type_aware(
                chunk_results, multimodal_data_list, doc_id
            )

            # Stage 6: Use LightRAG's batch merge
            await self._batch_merge_lightrag_style_type_aware(
                enhanced_chunk_results, file_path, doc_id
            )

            # Extract complete (100%)
            if progress_callback:
                await progress_callback(
                    current_file=file_path,
                    current_file_stage="extract",
                    current_file_stage_progress=100,  # Extract complete (100%)
                )

        # Report final completion (100%)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="completed",
                current_file_stage_progress=100,  # All steps complete (100%)
            )

    def _convert_to_lightrag_chunks_type_aware(
            self, multimodal_data_list: List[Dict[str, Any]], file_path: str, doc_id: str
    ) -> Dict[str, Any]:
        """Convert multimodal data to LightRAG standard chunks format"""

        chunks = {}

        for data in multimodal_data_list:
            description = data["description"]
            entity_info = data["entity_info"]
            chunk_order_index = data["chunk_order_index"]
            content_type = data["content_type"]
            original_item = data["original_item"]

            # Apply the appropriate chunk template based on content type
            formatted_chunk_content = self._apply_chunk_template(
                content_type, original_item, description
            )

            # Generate chunk_id
            chunk_id = compute_chunk_id(formatted_chunk_content, doc_id)

            # Calculate tokens
            tokens = len(self.lightrag.tokenizer.encode(formatted_chunk_content))

            # Use full path or basename based on config
            file_ref = self._get_file_reference(file_path)

            # Build LightRAG standard chunk format
            chunks[chunk_id] = {
                "content": formatted_chunk_content,  # Now uses the templated content
                "tokens": tokens,
                "full_doc_id": doc_id,
                "chunk_order_index": chunk_order_index,
                "file_path": file_ref,
                "llm_cache_list": [],  # LightRAG will populate this field
                "enabled": True,
                # Multimodal-specific metadata
                "is_multimodal": True,
                "modal_entity_name": entity_info["entity_name"],
                "original_type": data["content_type"],
                "page_idx": data["item_info"].get("page_idx", 0),
            }

        self.logger.debug(
            f"Converted {len(chunks)} multimodal items to multimodal chunks format"
        )
        return chunks

    def _apply_chunk_template(
            self, content_type: str, original_item: Dict[str, Any], description: str
    ) -> str:
        """
        Apply the appropriate chunk template based on content type

        Args:
            content_type: Type of content (image, table, equation, generic)
            original_item: Original multimodal item data
            description: Enhanced description generated by the processor

        Returns:
            Formatted chunk content using the appropriate template
        """
        from raganything.prompt import PROMPTS

        try:
            if content_type == "image":
                image_path = original_item.get("img_path", "")
                captions = original_item.get(
                    "image_caption", original_item.get("img_caption", [])
                )
                footnotes = original_item.get(
                    "image_footnote", original_item.get("img_footnote", [])
                )

                return PROMPTS["image_chunk"].format(
                    image_path=image_path,
                    captions=", ".join(captions) if captions else "None",
                    footnotes=", ".join(footnotes) if footnotes else "None",
                    enhanced_caption=description,
                )

            elif content_type == "table":
                table_img_path = original_item.get("img_path", "")
                table_caption = original_item.get("table_caption", [])
                table_body = original_item.get("table_body", "")
                table_footnote = original_item.get("table_footnote", [])

                return PROMPTS["table_chunk"].format(
                    table_img_path=table_img_path,
                    table_caption=", ".join(table_caption) if table_caption else "None",
                    table_body=table_body,
                    table_footnote=", ".join(table_footnote)
                    if table_footnote
                    else "None",
                    enhanced_caption=description,
                )

            elif content_type == "equation":
                equation_text = original_item.get("text", "")
                equation_format = original_item.get("text_format", "")

                return PROMPTS["equation_chunk"].format(
                    equation_text=equation_text,
                    equation_format=equation_format,
                    enhanced_caption=description,
                )

            else:  # generic or unknown types
                content = str(original_item.get("content", original_item))

                return PROMPTS["generic_chunk"].format(
                    content_type=content_type.title(),
                    content=content,
                    enhanced_caption=description,
                )

        except Exception as e:
            self.logger.warning(
                f"Error applying chunk template for {content_type}: {e}"
            )
            # Fallback to just the description if template fails
            return description

    async def _store_chunks_to_lightrag_storage_type_aware(
            self, chunks: Dict[str, Any]
    ):
        """Store chunks to storage"""
        try:
            # Store in text_chunks storage (required for extract_entities)
            await self.lightrag.text_chunks.upsert(chunks)

            # Store in chunks vector database for retrieval
            await self.lightrag.chunks_vdb.upsert(chunks)

            self.logger.debug(f"Stored {len(chunks)} multimodal chunks to storage")

        except Exception as e:
            self.logger.error(f"Error storing chunks to storage: {e}")
            raise

    async def _store_multimodal_main_entities(
            self,
            multimodal_data_list: List[Dict[str, Any]],
            lightrag_chunks: Dict[str, Any],
            file_path: str,
            doc_id: str = None,
    ):
        """
        Store multimodal main entities to entities_vdb and full_entities.
        This ensures that entities like "TableName (table)" are properly indexed.

        Args:
            multimodal_data_list: List of processed multimodal data with entity info
            lightrag_chunks: Chunks in LightRAG format (already formatted with templates)
            file_path: File path for the entities
            doc_id: Document ID for full_entities storage
        """
        if not multimodal_data_list:
            return

        # Create entities_vdb entries for all multimodal main entities
        entities_to_store = {}

        # Use full path or basename based on config
        file_ref = self._get_file_reference(file_path)

        for data in multimodal_data_list:
            entity_info = data["entity_info"]
            entity_name = entity_info["entity_name"]
            description = data["description"]
            content_type = data["content_type"]
            original_item = data["original_item"]

            # Apply the same chunk template to get the formatted content
            formatted_chunk_content = self._apply_chunk_template(
                content_type, original_item, description
            )

            # Generate chunk_id using the formatted content (same as in _convert_to_lightrag_chunks)
            chunk_id = compute_chunk_id(formatted_chunk_content, doc_id)

            # Generate entity_id using LightRAG's standard format
            entity_id = compute_mdhash_id(entity_name, prefix="ent-")

            # Create entity data in LightRAG format
            entity_data = {
                "entity_name": entity_name,
                "entity_type": entity_info.get("entity_type", content_type),
                "content": entity_info.get("summary", description),
                "source_id": chunk_id,
                "file_path": file_ref,
            }

            entities_to_store[entity_id] = entity_data

        if entities_to_store:
            try:
                # Store entities in knowledge graph
                for entity_id, entity_data in entities_to_store.items():
                    entity_name = entity_data["entity_name"]

                    # Create node data for knowledge graph
                    node_data = {
                        "entity_id": entity_name,
                        "entity_type": entity_data["entity_type"],
                        "description": entity_data["content"],
                        "source_id": entity_data["source_id"],
                        "file_path": entity_data["file_path"],
                        "created_at": int(time.time()),
                    }

                    # Store in knowledge graph
                    await self.lightrag.chunk_entity_relation_graph.upsert_node(
                        entity_name, node_data
                    )

                # Store in entities_vdb
                await self.lightrag.entities_vdb.upsert(entities_to_store)
                await self.lightrag.entities_vdb.index_done_callback()

                # NEW: Store multimodal main entities in full_entities storage
                if doc_id and self.lightrag.full_entities:
                    await self._store_multimodal_entities_to_full_entities(
                        entities_to_store, doc_id
                    )

                self.logger.debug(
                    f"Stored {len(entities_to_store)} multimodal main entities to knowledge graph, entities_vdb, and full_entities"
                )

            except Exception as e:
                self.logger.error(f"Error storing multimodal main entities: {e}")
                raise

    async def _store_multimodal_entities_to_full_entities(
            self, entities_to_store: Dict[str, Any], doc_id: str
    ):
        """
        Store multimodal main entities to full_entities storage.

        Args:
            entities_to_store: Dictionary of entities to store
            doc_id: Document ID for grouping entities
        """
        try:
            # Get current full_entities data for this document
            current_doc_entities = await self.lightrag.full_entities.get_by_id(doc_id)

            if current_doc_entities is None:
                # Create new document entry
                entity_names = list(
                    entity_data["entity_name"]
                    for entity_data in entities_to_store.values()
                )
                doc_entities_data = {
                    "entity_names": entity_names,
                    "count": len(entity_names),
                    "update_time": int(time.time()),
                }
            else:
                # Update existing document entry
                existing_entity_names = set(
                    current_doc_entities.get("entity_names", [])
                )
                new_entity_names = [
                    entity_data["entity_name"]
                    for entity_data in entities_to_store.values()
                ]

                # Add new multimodal entities to the list (avoid duplicates)
                for entity_name in new_entity_names:
                    existing_entity_names.add(entity_name)

                doc_entities_data = {
                    "entity_names": list(existing_entity_names),
                    "count": len(existing_entity_names),
                    "update_time": int(time.time()),
                }

            # Store updated data
            await self.lightrag.full_entities.upsert({doc_id: doc_entities_data})
            await self.lightrag.full_entities.index_done_callback()

            self.logger.debug(
                f"Added {len(entities_to_store)} multimodal main entities to full_entities for doc {doc_id}"
            )

        except Exception as e:
            self.logger.error(
                f"Error storing multimodal entities to full_entities: {e}"
            )
            raise

    async def _batch_extract_entities_lightrag_style_type_aware(
            self, lightrag_chunks: Dict[str, Any]
    ) -> List[Tuple]:
        """Use LightRAG's extract_entities for batch entity relation extraction"""
        from lightrag.kg.shared_storage import (
            get_namespace_data,
            get_pipeline_status_lock,
        )
        from lightrag.operate import extract_entities

        # Get pipeline status (consistent with LightRAG)
        pipeline_status = await get_namespace_data("pipeline_status")
        pipeline_status_lock = get_pipeline_status_lock()

        # Directly use LightRAG's extract_entities
        chunk_results = await extract_entities(
            chunks=lightrag_chunks,
            global_config=self.lightrag.__dict__,
            pipeline_status=pipeline_status,
            pipeline_status_lock=pipeline_status_lock,
            llm_response_cache=self.lightrag.llm_response_cache,
            text_chunks_storage=self.lightrag.text_chunks,
        )

        self.logger.info(
            f"Extracted entities from {len(lightrag_chunks)} multimodal chunks"
        )
        return chunk_results

    async def _batch_add_belongs_to_relations_type_aware(
            self,
            chunk_results: List[Tuple],
            multimodal_data_list: List[Dict[str, Any]],
            doc_id: str,
    ) -> List[Tuple]:
        """Add belongs_to relations for multimodal entities"""
        # Create mapping from chunk_id to modal_entity_name
        chunk_to_modal_entity = {}
        chunk_to_file_path = {}

        for data in multimodal_data_list:
            description = data["description"]
            content_type = data["content_type"]
            original_item = data["original_item"]

            # Use the same template formatting as in _convert_to_lightrag_chunks_type_aware
            formatted_chunk_content = self._apply_chunk_template(
                content_type, original_item, description
            )
            chunk_id = compute_chunk_id(formatted_chunk_content, doc_id)

            chunk_to_modal_entity[chunk_id] = data["entity_info"]["entity_name"]
            chunk_to_file_path[chunk_id] = data.get("file_path", "multimodal_content")

        enhanced_chunk_results = []
        belongs_to_count = 0

        for maybe_nodes, maybe_edges in chunk_results:
            # Find corresponding modal_entity_name for this chunk
            chunk_id = None
            for nodes_dict in maybe_nodes.values():
                if nodes_dict:
                    chunk_id = nodes_dict[0].get("source_id")
                    break

            if chunk_id and chunk_id in chunk_to_modal_entity:
                modal_entity_name = chunk_to_modal_entity[chunk_id]
                file_path = chunk_to_file_path.get(chunk_id, "multimodal_content")

                # Add belongs_to relations for all extracted entities
                for entity_name in maybe_nodes.keys():
                    if entity_name != modal_entity_name:  # Avoid self-relation
                        belongs_to_relation = {
                            "src_id": entity_name,
                            "tgt_id": modal_entity_name,
                            "description": f"Entity {entity_name} belongs to {modal_entity_name}",
                            "keywords": "belongs_to,part_of,contained_in",
                            "source_id": chunk_id,
                            "weight": 10.0,
                            "file_path": file_path,
                        }

                        # Add to maybe_edges
                        edge_key = (entity_name, modal_entity_name)
                        if edge_key not in maybe_edges:
                            maybe_edges[edge_key] = []
                        maybe_edges[edge_key].append(belongs_to_relation)
                        belongs_to_count += 1

            enhanced_chunk_results.append((maybe_nodes, maybe_edges))

        self.logger.info(
            f"Added {belongs_to_count} belongs_to relations for multimodal entities"
        )
        return enhanced_chunk_results

    async def _batch_merge_lightrag_style_type_aware(
            self, enhanced_chunk_results: List[Tuple], file_path: str, doc_id: str = None
    ):
        """Use LightRAG's merge_nodes_and_edges for batch merge"""
        from lightrag.kg.shared_storage import (
            get_namespace_data,
            get_pipeline_status_lock,
        )
        from lightrag.operate import merge_nodes_and_edges

        pipeline_status = await get_namespace_data("pipeline_status")
        pipeline_status_lock = get_pipeline_status_lock()

        # Use full path or basename based on config
        file_ref = self._get_file_reference(file_path)

        await merge_nodes_and_edges(
            chunk_results=enhanced_chunk_results,
            knowledge_graph_inst=self.lightrag.chunk_entity_relation_graph,
            entity_vdb=self.lightrag.entities_vdb,
            relationships_vdb=self.lightrag.relationships_vdb,
            global_config=self.lightrag.__dict__,
            full_entities_storage=self.lightrag.full_entities,
            full_relations_storage=self.lightrag.full_relations,
            doc_id=doc_id,
            pipeline_status=pipeline_status,
            pipeline_status_lock=pipeline_status_lock,
            llm_response_cache=self.lightrag.llm_response_cache,
            current_file_number=1,
            total_files=1,
            file_path=file_ref,
        )

        await self.lightrag._insert_done()

    async def _update_doc_status_with_chunks_type_aware(
            self, doc_id: str, chunk_ids: List[str]
    ):
        """Update document status with multimodal chunks"""
        try:
            # Get current document status
            current_doc_status = await self.lightrag.doc_status.get_by_id(doc_id)

            if current_doc_status:
                existing_chunks_list = current_doc_status.get("chunks_list", [])
                existing_chunks_count = current_doc_status.get("chunks_count", 0)

                # Add multimodal chunks to the standard chunks_list
                updated_chunks_list = existing_chunks_list + chunk_ids
                updated_chunks_count = existing_chunks_count + len(chunk_ids)

                # Update document status with integrated chunk list
                await self.lightrag.doc_status.upsert(
                    {
                        doc_id: {
                            **current_doc_status,  # Keep existing fields
                            "chunks_list": updated_chunks_list,  # Integrated chunks list
                            "chunks_count": updated_chunks_count,  # Updated total count
                            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                        }
                    }
                )

                # Ensure doc_status update is persisted to disk
                await self.lightrag.doc_status.index_done_callback()

                self.logger.info(
                    f"Updated doc_status: added {len(chunk_ids)} multimodal chunks to standard chunks_list "
                    f"(total chunks: {updated_chunks_count})"
                )

        except Exception as e:
            self.logger.warning(
                f"Error updating doc_status with multimodal chunks: {e}"
            )

    async def _mark_multimodal_processing_complete(self, doc_id: str):
        """Mark multimodal content processing as complete in the document status."""
        try:
            current_doc_status = await self.lightrag.doc_status.get_by_id(doc_id)
            if current_doc_status:
                await self.lightrag.doc_status.upsert(
                    {
                        doc_id: {
                            **current_doc_status,
                            "multimodal_processed": True,
                            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                        }
                    }
                )
                await self.lightrag.doc_status.index_done_callback()
                self.logger.debug(
                    f"Marked multimodal content processing as complete for document {doc_id}"
                )
        except Exception as e:
            self.logger.warning(
                f"Error marking multimodal processing as complete for document {doc_id}: {e}"
            )

    async def is_document_fully_processed(self, doc_id: str) -> bool:
        """
        Check if a document is fully processed (both text and multimodal content).

        Args:
            doc_id: Document ID to check

        Returns:
            bool: True if both text and multimodal content are processed
        """
        try:
            doc_status = await self.lightrag.doc_status.get_by_id(doc_id)
            if not doc_status:
                return False

            text_processed = doc_status.get("status") == DocStatus.PROCESSED
            multimodal_processed = doc_status.get("multimodal_processed", False)

            return text_processed and multimodal_processed

        except Exception as e:
            self.logger.error(
                f"Error checking document processing status for {doc_id}: {e}"
            )
            return False

    async def get_document_processing_status(self, doc_id: str) -> Dict[str, Any]:
        """
        Get detailed processing status for a document.

        Args:
            doc_id: Document ID to check

        Returns:
            Dict with processing status details
        """
        try:
            doc_status = await self.lightrag.doc_status.get_by_id(doc_id)
            if not doc_status:
                return {
                    "exists": False,
                    "text_processed": False,
                    "multimodal_processed": False,
                    "fully_processed": False,
                    "chunks_count": 0,
                }

            text_processed = doc_status.get("status") == DocStatus.PROCESSED
            multimodal_processed = doc_status.get("multimodal_processed", False)
            fully_processed = text_processed and multimodal_processed

            return {
                "exists": True,
                "text_processed": text_processed,
                "multimodal_processed": multimodal_processed,
                "fully_processed": fully_processed,
                "chunks_count": doc_status.get("chunks_count", 0),
                "chunks_list": doc_status.get("chunks_list", []),
                "status": doc_status.get("status", ""),
                "updated_at": doc_status.get("updated_at", ""),
                "raw_status": doc_status,
            }

        except Exception as e:
            self.logger.error(
                f"Error getting document processing status for {doc_id}: {e}"
            )
            return {
                "exists": False,
                "error": str(e),
                "text_processed": False,
                "multimodal_processed": False,
                "fully_processed": False,
                "chunks_count": 0,
            }

    async def process_document_complete(
            self,
            file_path: str,
            output_dir: str = None,
            parse_method: str = None,
            display_stats: bool = None,
            split_by_character: str | None = None,
            split_by_character_only: bool = False,
            doc_id: str | None = None,
            file_name: str | None = None,
            progress_callback=None,  # Optional callback for progress updates
            **kwargs,
    ):
        """
        Complete document processing workflow

        Args:
            file_path: Path to the file to process
            output_dir: output directory (defaults to config.parser_output_dir)
            parse_method: Parse method (defaults to config.parse_method)
            display_stats: Whether to display content statistics (defaults to config.display_content_stats)
            split_by_character: Optional character to split the text by
            split_by_character_only: If True, split only by the specified character
            doc_id: Optional document ID, if not provided will be generated from content
            progress_callback: Optional callback for progress updates
            **kwargs: Additional parameters for parser (e.g., lang, device, start_page, end_page, formula, table, backend, source)
        """
        # Ensure LightRAG is initialized
        await self._ensure_lightrag_initialized()

        # Use config defaults if not provided
        if output_dir is None:
            output_dir = self.config.parser_output_dir
        if parse_method is None:
            parse_method = self.config.parse_method
        if display_stats is None:
            display_stats = self.config.display_content_stats

        self.logger.info(f"Starting complete document processing: {file_path}")

        # Track overall progress for current file (0-100% across all steps)
        # Step 1: Parsing (0-40%)
        # Step 2: Separate content (40-50%)
        # Step 3: Text Insert (50-70%)
        # Step 4: Multimodal (70-100%)

        # Step 1: Parse document
        # Note: parse_document() already reports current_file_stage_progress=10 at parsing start,
        # so we don't need to report it again here.

        try:
            content_list, content_based_doc_id = await self.parse_document(
                file_path, output_dir, parse_method, display_stats, progress_callback, **kwargs
            )
        except asyncio.CancelledError:
            raise

        # Parsing complete (40%) - removed, parse_document will report this

        # Use provided doc_id or fall back to content-based doc_id
        if doc_id is None:
            if file_name is None:
                file_name = self._get_file_reference(file_path)
            doc_id = self._scope_doc_id_to_file_name(
                content_based_doc_id, file_name
            )

        content_list, converted_tables = self._normalize_table_content_for_ingestion(
            file_path,
            content_list,
            table_processing_enabled=self.config.enable_table_processing,
        )
        if converted_tables:
            self.logger.info(
                "Converted %s table block(s) to plain text: %s",
                converted_tables,
                file_path,
            )

        if self._is_hybrid_image_source(file_path) and not content_list:
            return await self._complete_image_without_text(
                doc_id,
                file_path,
                file_name,
                parse_method,
                progress_callback,
            )

        # Step 2: Separate text and multimodal content (40-50%)
        # Prefer parser heading metadata and fall back to conservative heading
        # inference for prose documents. Tabular rows must not be inferred as headings.
        use_chapter_structure = has_chapter_structure(
            content_list,
            allow_heuristic=Path(file_path).suffix.lower()
            not in {".csv", ".tsv", ".xlsx", ".xls"},
        )

        if use_chapter_structure:
            text_chunks, multimodal_items, chapter_page_boundaries = separate_content_by_chapters(content_list)
            self.logger.info(f"Using chapter-based separation, detected {len(text_chunks)} chapters")
        else:
            # Fallback to original separation
            text_content, multimodal_items, page_boundaries = separate_content(content_list)
            text_chunks = [text_content] if text_content.strip() else []
            chapter_page_boundaries = [page_boundaries] if text_chunks else []

        # Filter multimodal items based on enabled processing types
        # Disabled types are converted to text (captions/descriptions) instead of being discarded
        if multimodal_items:
            enabled_types = set()
            if self.config.enable_image_processing:
                enabled_types.add("image")
            if self.config.enable_table_processing:
                enabled_types.add("table")
            if self.config.enable_equation_processing:
                enabled_types.add("equation")

            disabled_items = [item for item in multimodal_items if item.get("type") not in enabled_types]
            if disabled_items:
                disabled_text_parts = []
                for item in disabled_items:
                    # Extract any available text from disabled items (captions, descriptions, raw text)
                    captions = item.get("image_caption", item.get("img_caption", []))
                    if captions:
                        disabled_text_parts.append(f"[{item.get('type', 'content').title()}: {', '.join(captions)}]")
                    elif item.get("text", "").strip():
                        disabled_text_parts.append(item["text"].strip())
                    elif item.get("html", "").strip():
                        disabled_text_parts.append(item["html"].strip())

                if disabled_text_parts:
                    disabled_text_joined = "\n\n".join(disabled_text_parts)
                    # Add disabled text to each chapter chunk
                    if text_chunks:
                        text_chunks[-1] = text_chunks[-1] + "\n\n" + disabled_text_joined
                    else:
                        text_chunks = [disabled_text_joined]

                # Keep only enabled multimodal items
                multimodal_items = [item for item in multimodal_items if item.get("type") in enabled_types]
                self.logger.info(
                    f"Filtered out {len(disabled_items)} disabled multimodal items, converted to text. Remaining: {len(multimodal_items)}")

        ext = Path(file_path).suffix.lower()
        split_by_character = None
        split_by_character_only = False
        if ext in {".csv", ".tsv", ".xlsx", ".xls"}:
            split_by_character = "\n"
            split_by_character_only = True
            if text_chunks:
                text_chunks = [
                    "\n".join([line.strip() for line in chunk.splitlines() if line.strip()])
                    for chunk in text_chunks
                ]

        # Step 2 complete (50%)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="separating",
                current_file_stage_progress=50,  # Content separated (50%)
                # Publish this before text insertion so the progress mapper can
                # reserve 70-100% only when multimodal work really exists.
                multimodal_total=len(multimodal_items),
            )

        # Step 2.5: Set content source for context extraction in multimodal processing
        if hasattr(self, "set_content_source_for_context") and multimodal_items:
            self.logger.info(
                "Setting content source for context-aware multimodal processing..."
            )
            self.set_content_source_for_context(
                content_list, self.config.content_format
            )

        # Step 3: Insert pure text content with all parameters - report text insert stage start (50%)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="text_insert",
                current_file_stage_progress=50,  # Start text insert (50%)
            )

        if text_chunks:
            if file_name is None:
                # Use full path or basename based on config
                file_name = self._get_file_reference(file_path)
            await insert_text_content(
                self.lightrag,
                input=text_chunks,
                file_paths=file_name,
                split_by_character=split_by_character,
                split_by_character_only=split_by_character_only,
                ids=doc_id,
                config=self.config,
                chapter_page_boundaries=chapter_page_boundaries,
            )
            self.logger.info(f"Inserted {len(text_chunks)} chapter chunks for {file_path}")
        else:
            # Determine file reference even if no text content
            if file_name is None:
                file_name = self._get_file_reference(file_path)

        # Text insert complete (70%)
        if progress_callback:
            await progress_callback(
                current_file=file_path,
                current_file_stage="text_insert",
                current_file_stage_progress=70,  # Text insert complete (70%)
            )

        # Step 4: Process multimodal content (using specialized processors)
        if multimodal_items:
            # Start multimodal processing (70%)
            if progress_callback:
                await progress_callback(
                    current_file=file_path,
                    current_file_stage="multimodal",
                    current_file_stage_progress=70,  # Start multimodal (70%)
                )

            await self._process_multimodal_content(
                multimodal_items=multimodal_items,
                file_path=file_name,
                doc_id=doc_id,
                progress_callback=progress_callback,
                progress_start=70,  # Multimodal stage: 70-90%
                progress_end=90,
            )

            # Note: multimodal complete is now followed by extract stage
            # Extract stage will report 90-100% progress and final completion
        else:
            # If no multimodal content, mark multimodal processing as complete
            # This ensures the document status properly reflects completion of all processing
            await self._mark_multimodal_processing_complete(doc_id)
            self.logger.debug(
                f"No multimodal content found in document {doc_id}, marked multimodal processing as complete"
            )
            # Report completion (100%)
            if progress_callback:
                await progress_callback(
                    current_file=file_path,
                    current_file_stage="completed",
                    current_file_stage_progress=100,  # All steps complete (100%)
                )

        metadata_recorded = await self._record_ingestion_source_metadata(
            doc_id,
            file_path,
            file_name,
            parse_method,
            split_by_character,
            split_by_character_only,
        )
        if not metadata_recorded:
            raise RuntimeError(
                f"Document insertion did not reach processed state: {file_path}"
            )

        self.logger.info(f"Document {file_path} processing complete!")
        return True

    async def process_document_complete_lightrag_api(
            self,
            file_path: str,
            output_dir: str = None,
            parse_method: str = None,
            display_stats: bool = None,
            split_by_character: str | None = None,
            split_by_character_only: bool = False,
            doc_id: str | None = None,
            scheme_name: str | None = None,
            parser: str | None = None,
            **kwargs,
    ):
        """
        API exclusively for LightRAG calls: Complete document processing workflow

        Args:
            file_path: Path to the file to process
            output_dir: output directory (defaults to config.parser_output_dir)
            parse_method: Parse method (defaults to config.parse_method)
            display_stats: Whether to display content statistics (defaults to config.display_content_stats)
            split_by_character: Optional character to split the text by
            split_by_character_only: If True, split only by the specified character
            doc_id: Optional document ID, if not provided will be generated from content
            **kwargs: Additional parameters for parser (e.g., lang, device, start_page, end_page, formula, table, backend, source)
        """
        # Use full path or basename based on config
        file_name = self._get_file_reference(file_path)
        doc_pre_id = f"doc-pre-{file_name}"
        pipeline_status = None
        pipeline_status_lock = None

        if parser:
            self.config.parser = parser

        current_doc_status = await self.lightrag.doc_status.get_by_id(doc_pre_id)

        try:
            # Ensure LightRAG is initialized
            result = await self._ensure_lightrag_initialized()
            if not result["success"]:
                await self.lightrag.doc_status.upsert(
                    {
                        doc_pre_id: {
                            **current_doc_status,
                            "status": DocStatus.FAILED,
                            "error_msg": result["error"],
                        }
                    }
                )
                return False

            # Use config defaults if not provided
            if output_dir is None:
                output_dir = self.config.parser_output_dir
            if parse_method is None:
                parse_method = self.config.parse_method
            if display_stats is None:
                display_stats = self.config.display_content_stats

            self.logger.info(f"Starting complete document processing: {file_path}")

            # Initialize doc status
            current_doc_status = await self.lightrag.doc_status.get_by_id(doc_pre_id)
            if not current_doc_status:
                await self.lightrag.doc_status.upsert(
                    {
                        doc_pre_id: {
                            "status": DocStatus.READY,
                            "content": "",
                            "error_msg": "",
                            "content_summary": "",
                            "multimodal_content": [],
                            "scheme_name": scheme_name,
                            "content_length": 0,
                            "created_at": "",
                            "updated_at": "",
                            "file_path": file_name,
                        }
                    }
                )
                current_doc_status = await self.lightrag.doc_status.get_by_id(
                    doc_pre_id
                )

            from lightrag.kg.shared_storage import (
                get_namespace_data,
                get_pipeline_status_lock,
            )

            pipeline_status = await get_namespace_data("pipeline_status")
            pipeline_status_lock = get_pipeline_status_lock()

            # Set processing status
            async with pipeline_status_lock:
                pipeline_status.update({"scan_disabled": True})
                pipeline_status["history_messages"].append("Now is not allowed to scan")

            await self.lightrag.doc_status.upsert(
                {
                    doc_pre_id: {
                        **current_doc_status,
                        "status": DocStatus.HANDLING,
                        "error_msg": "",
                    }
                }
            )

            content_list = []
            content_based_doc_id = ""

            try:
                # Step 1: Parse document
                content_list, content_based_doc_id = await self.parse_document(
                    file_path, output_dir, parse_method, display_stats, **kwargs
                )
            except MineruExecutionError as e:
                error_message = e.error_msg
                if isinstance(e.error_msg, list):
                    error_message = "\n".join(e.error_msg)
                await self.lightrag.doc_status.upsert(
                    {
                        doc_pre_id: {
                            **current_doc_status,
                            "status": DocStatus.FAILED,
                            "error_msg": error_message,
                        }
                    }
                )
                self.logger.info(
                    f"Error processing document {file_path}: MineruExecutionError"
                )
                return False
            except Exception as e:
                await self.lightrag.doc_status.upsert(
                    {
                        doc_pre_id: {
                            **current_doc_status,
                            "status": DocStatus.FAILED,
                            "error_msg": str(e),
                        }
                    }
                )
                self.logger.info(f"Error processing document {file_path}: {str(e)}")
                return False

            # Use provided doc_id or fall back to content-based doc_id
            if doc_id is None:
                doc_id = self._scope_doc_id_to_file_name(
                    content_based_doc_id, file_name
                )

            content_list, converted_tables = self._normalize_table_content_for_ingestion(
                file_path,
                content_list,
                table_processing_enabled=self.config.enable_table_processing,
            )
            if converted_tables:
                self.logger.info(
                    "Converted %s table block(s) to plain text: %s",
                    converted_tables,
                    file_path,
                )

            if self._is_hybrid_image_source(file_path) and not content_list:
                completed = await self._complete_image_without_text(
                    doc_id,
                    file_path,
                    file_name,
                    parse_method,
                )
                await self.lightrag.doc_status.delete([doc_pre_id])
                await self.lightrag.doc_status.index_done_callback()
                return completed

            # Step 2: Separate text and multimodal content
            use_chapter_structure = has_chapter_structure(
                content_list,
                allow_heuristic=Path(file_path).suffix.lower()
                not in {".csv", ".tsv", ".xlsx", ".xls"},
            )

            if use_chapter_structure:
                text_chunks, multimodal_items, chapter_page_boundaries = separate_content_by_chapters(content_list)
                self.logger.info(f"Using chapter-based separation, detected {len(text_chunks)} chapters")
            else:
                text_content, multimodal_items, page_boundaries = separate_content(content_list)
                text_chunks = [text_content] if text_content.strip() else []
                chapter_page_boundaries = [page_boundaries] if text_chunks else []

            ext = Path(file_path).suffix.lower()
            split_by_character = None
            split_by_character_only = False
            if ext in {".csv", ".tsv", ".xlsx", ".xls"}:
                split_by_character = "\n"
                split_by_character_only = True
                if text_chunks:
                    text_chunks = [
                        "\n".join([line.strip() for line in chunk.splitlines() if line.strip()])
                        for chunk in text_chunks
                    ]

            # Step 2.5: Set content source for context extraction in multimodal processing
            if hasattr(self, "set_content_source_for_context") and multimodal_items:
                self.logger.info(
                    "Setting content source for context-aware multimodal processing..."
                )
                self.set_content_source_for_context(
                    content_list, self.config.content_format
                )

            # Step 3: Insert pure text content and multimodal content with all parameters
            if text_chunks:
                await insert_text_content_with_multimodal_content(
                    self.lightrag,
                    input=text_chunks,
                    multimodal_content=multimodal_items,
                    file_paths=file_name,
                    split_by_character=split_by_character,
                    split_by_character_only=split_by_character_only,
                    ids=doc_id,
                    scheme_name=scheme_name,
                    config=self.config,
                    chapter_page_boundaries=chapter_page_boundaries,
                )

            metadata_recorded = await self._record_ingestion_source_metadata(
                doc_id,
                file_path,
                file_name,
                parse_method,
                split_by_character,
                split_by_character_only,
            )
            if not metadata_recorded:
                raise RuntimeError(
                    f"Document insertion did not reach processed state: {file_path}"
                )
            # The pre-parse record is only transient progress state. Keeping it
            # after success creates a second apparent document for the same
            # file and can leave the UI showing a permanent HANDLING record.
            await self.lightrag.doc_status.delete([doc_pre_id])
            await self.lightrag.doc_status.index_done_callback()

            self.logger.info(f"Document {file_path} processing completed successfully")
            return True

        except Exception as e:
            self.logger.error(f"Error processing document {file_path}: {str(e)}")
            self.logger.debug("Exception details:", exc_info=True)

            # Update doc status to Failed
            await self.lightrag.doc_status.upsert(
                {
                    doc_pre_id: {
                        **current_doc_status,
                        "status": DocStatus.FAILED,
                        "error_msg": str(e),
                    }
                }
            )
            await self.lightrag.doc_status.index_done_callback()

            # Update pipeline status
            if pipeline_status_lock and pipeline_status:
                try:
                    async with pipeline_status_lock:
                        pipeline_status.update({"scan_disabled": False})
                        error_msg = (
                            f"RAGAnything processing failed for {file_name}: {str(e)}"
                        )
                        pipeline_status["latest_message"] = error_msg
                        pipeline_status["history_messages"].append(error_msg)
                        pipeline_status["history_messages"].append(
                            "Now is allowed to scan"
                        )
                except Exception as pipeline_update_error:
                    self.logger.error(
                        f"Failed to update pipeline status: {pipeline_update_error}"
                    )

            return False

        finally:
            try:
                if pipeline_status_lock and pipeline_status:
                    async with pipeline_status_lock:
                        pipeline_status.update({"scan_disabled": False})
                        pipeline_status["latest_message"] = (
                            f"RAGAnything processing completed for {file_name}"
                        )
                        pipeline_status["history_messages"].append(
                            f"RAGAnything processing completed for {file_name}"
                        )
                        pipeline_status["history_messages"].append("Now is allowed to scan")
            except Exception as e:
                self.logger.error(f"Error in process_document_complete finally block: {e}")

    async def insert_content_list(
            self,
            content_list: List[Dict[str, Any]],
            file_path: str = "unknown_document",
            split_by_character: str | None = None,
            split_by_character_only: bool = False,
            doc_id: str | None = None,
            display_stats: bool = None,
    ):
        """
        Insert content list directly without document parsing

        Args:
            content_list: Pre-parsed content list containing text and multimodal items.
                         Each item should be a dictionary with the following structure:
                         - Text: {"type": "text", "text": "content", "page_idx": 0}
                         - Image: {"type": "image", "img_path": "/absolute/path/to/image.jpg",
                                  "image_caption": ["caption"], "image_footnote": ["note"], "page_idx": 1}
                         - Table: {"type": "table", "table_body": "markdown table",
                                  "table_caption": ["caption"], "table_footnote": ["note"], "page_idx": 2}
                         - Equation: {"type": "equation", "latex": "LaTeX formula",
                                     "text": "description", "page_idx": 3}
                         - Generic: {"type": "custom_type", "content": "any content", "page_idx": 4}
            file_path: Reference file path/name for citation (defaults to "unknown_document")
            split_by_character: Optional character to split the text by
            split_by_character_only: If True, split only by the specified character
            doc_id: Optional document ID, if not provided will be generated from content
            display_stats: Whether to display content statistics (defaults to config.display_content_stats)

        Note:
            - img_path must be an absolute path to the image file
            - page_idx represents the page number where the content appears (0-based indexing)
            - Items are processed in the order they appear in the list
        """
        # Ensure LightRAG is initialized
        await self._ensure_lightrag_initialized()

        # Use config defaults if not provided
        if display_stats is None:
            display_stats = self.config.display_content_stats

        self.logger.info(
            f"Starting direct content list insertion for: {file_path} ({len(content_list)} items)"
        )

        # Generate doc_id based on content if not provided
        if doc_id is None:
            content_based_doc_id = self._generate_content_based_doc_id(content_list)
            doc_id = self._scope_doc_id_to_file_name(
                content_based_doc_id, self._get_file_reference(file_path)
            )

        # Display content statistics if requested
        if display_stats:
            self.logger.info("\nContent Information:")
            self.logger.info(f"* Total blocks in content_list: {len(content_list)}")

            # Count elements by type
            block_types: Dict[str, int] = {}
            for block in content_list:
                if isinstance(block, dict):
                    block_type = block.get("type", "unknown")
                    if isinstance(block_type, str):
                        block_types[block_type] = block_types.get(block_type, 0) + 1

            self.logger.info("* Content block types:")
            for block_type, count in block_types.items():
                self.logger.info(f"  - {block_type}: {count}")

        # Step 1: Separate text and multimodal content
        use_chapter_structure = has_chapter_structure(
            content_list,
            allow_heuristic=Path(file_path).suffix.lower()
            not in {".csv", ".tsv", ".xlsx", ".xls"},
        )

        if use_chapter_structure:
            text_chunks, multimodal_items, chapter_page_boundaries = separate_content_by_chapters(content_list)
            self.logger.info(f"Using chapter-based separation, detected {len(text_chunks)} chapters")
        else:
            text_content, multimodal_items, page_boundaries = separate_content(content_list)
            text_chunks = [text_content] if text_content.strip() else []
            chapter_page_boundaries = [page_boundaries] if text_chunks else []

        ext = Path(file_path).suffix.lower()
        split_by_character = None
        split_by_character_only = False
        if ext in {".csv", ".tsv", ".xlsx", ".xls"}:
            split_by_character = "\n"
            split_by_character_only = True
            if text_chunks:
                text_chunks = [
                    "\n".join([line.strip() for line in chunk.splitlines() if line.strip()])
                    for chunk in text_chunks
                ]

        # Step 1.5: Set content source for context extraction in multimodal processing
        if hasattr(self, "set_content_source_for_context") and multimodal_items:
            self.logger.info(
                "Setting content source for context-aware multimodal processing..."
            )
            self.set_content_source_for_context(
                content_list, self.config.content_format
            )

        # Step 2: Insert pure text content with all parameters
        if text_chunks:
            # Use full path or basename based on config
            file_ref = self._get_file_reference(file_path)
            await insert_text_content(
                self.lightrag,
                input=text_chunks,
                file_paths=file_ref,
                split_by_character=split_by_character,
                split_by_character_only=split_by_character_only,
                ids=doc_id,
                chapter_page_boundaries=chapter_page_boundaries,
            )
            self.logger.info(f"Inserted {len(text_chunks)} chapter chunks for {file_path}")
        else:
            # Determine file reference even if no text content
            file_ref = self._get_file_reference(file_path)

        # Step 3: Process multimodal content (using specialized processors)
        if multimodal_items:
            await self._process_multimodal_content(multimodal_items, file_ref, doc_id)
        else:
            # If no multimodal content, mark multimodal processing as complete
            # This ensures the document status properly reflects completion of all processing
            await self._mark_multimodal_processing_complete(doc_id)
            self.logger.debug(
                f"No multimodal content found in document {doc_id}, marked multimodal processing as complete"
            )

        self.logger.info(f"Content list insertion complete for: {file_path}")

#!/usr/bin/env python
"""
Example script demonstrating the integration of MinerU parser with RAGAnything

This example shows how to:
1. Process parsed documents with RAGAnything
2. Perform multimodal queries on the processed documents
3. Handle different types of content (text, images, tables)
"""

import os
import asyncio
import argparse
import json
import logging
import logging.config
import re
from pathlib import Path
import time
from typing import AsyncGenerator

# MinerU reads MINERU_TOOLS_CONFIG_JSON when its modules are imported. Configure
# the project-local file before importing LightRAG/RAGAnything so local model
# paths travel with the project instead of falling back to ~/mineru.json.
_PROJECT_MINERU_CONFIG = Path(__file__).resolve().parent / "mineru.json"
if _PROJECT_MINERU_CONFIG.is_file():
    os.environ.setdefault(
        "MINERU_TOOLS_CONFIG_JSON", str(_PROJECT_MINERU_CONFIG)
    )

# Add project root directory to Python path
import sys

import numpy as np
from lightrag.base import DocStatus, DocProcessingStatus

sys.path.append(str(Path(__file__).parent.parent))

from lightrag.llm.openai import openai_complete_if_cache, openai_embed
from lightrag.utils import logger, set_verbose_debug, wrap_embedding_func_with_attrs
from raganything import RAGAnything, RAGAnythingConfig
from lightrag.prompt import PROMPTS
from readerwriterlock import rwlock
from query_rewrite import rewrite_query as rewrite_query_for_retrieval


def configure_logging(enable_file_handler: bool = False):
    """Configure logging for the application

    Args:
        enable_file_handler: If True, enable file logging handler. If False, only console output.
    """
    # Get log directory path from environment variable or use current directory
    log_dir = os.getenv("KNG_LOG_DIR", os.getcwd())
    time_str = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    log_file_path = os.path.abspath(os.path.join(log_dir, f"kng_{time_str}.log"))

    if enable_file_handler:
        print(f"\nKnG log file: {log_file_path}\n")
        os.makedirs(log_dir, exist_ok=True)

        # Get log file max size and backup count from environment variables
        log_max_bytes = int(os.getenv("LOG_MAX_BYTES", 10485760))  # Default 10MB
        log_backup_count = int(os.getenv("LOG_BACKUP_COUNT", 5))  # Default 5 backups

        file_handler_config = {
            "formatter": "detailed",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": log_file_path,
            "maxBytes": log_max_bytes,
            "backupCount": log_backup_count,
            "encoding": "utf-8",
        }
    else:
        file_handler_config = {}

    level = logging.getLevelName(os.getenv("KNG_LOG_LEVEL", "INFO"))

    handlers_config = {
        "console": {
            "formatter": "default",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
        },
    }

    if enable_file_handler:
        handlers_config["file"] = file_handler_config

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {
                    "format": "%(levelname)s: %(message)s",
                },
                "detailed": {
                    "format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
                },
            },
            "handlers": handlers_config,
            "loggers": {
                "lightrag": {
                    "handlers": ["console", "file"] if enable_file_handler else ["console"],
                    "level": level,
                    "propagate": False,
                },
            },
        }
    )

    # Set the logger level to INFO
    logger.setLevel(level)
    # Enable verbose debug if needed
    set_verbose_debug(level == logging.DEBUG)

supported_extensions: tuple = (
    ".txt",
    ".md",
    ".pdf",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".xls",
    ".xlsx",
    ".rtf",  # Rich Text Format
    ".odt",  # OpenDocument Text
    ".tex",  # LaTeX
    ".epub",  # Electronic Publication
    ".html",  # HyperText Markup Language
    ".htm",  # HyperText Markup Language
    ".csv",  # Comma-Separated Values
    ".json",  # JavaScript Object Notation
    ".xml",  # eXtensible Markup Language
    ".yaml",  # YAML Ain't Markup Language
    ".yml",  # YAML
    ".log",  # Log files
    ".conf",  # Configuration files
    ".ini",  # Initialization files
    ".properties",  # Java properties files
    ".sql",  # SQL scripts
    ".bat",  # Batch files
    ".sh",  # Shell scripts
    ".c",  # C source code
    ".cpp",  # C++ source code
    ".py",  # Python source code
    ".java",  # Java source code
    ".js",  # JavaScript source code
    ".ts",  # TypeScript source code
    ".swift",  # Swift source code
    ".go",  # Go source code
    ".rb",  # Ruby source code
    ".php",  # PHP source code
    ".css",  # Cascading Style Sheets
    ".scss",  # Sassy CSS
    ".less",  # LESS CSS
)

image_extensions: tuple = (
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".tiff",
    ".tif",
    ".gif",
    ".webp",
)


def get_scan_supported_extensions(parser: str | None) -> tuple[str, ...]:
    """Return the file types discoverable by the selected scan parser.

    Standalone images use the retained image-to-PDF workflow only in Hybrid
    mode.  MinerU and Docling modes keep their existing scan behavior.
    """
    if (parser or "hybrid").lower() == "hybrid":
        return supported_extensions + image_extensions
    return supported_extensions

class FileInfo:
    def __init__(self, name: str, is_dir: bool, files_count: int, last_modified_timestamp: float, size: int, doc_status: DocProcessingStatus, path: str = ""):
        self.name = name
        self.is_dir = is_dir
        self.files_count = files_count
        self.last_modified_timestamp = last_modified_timestamp
        self.size = size
        self.doc_status = doc_status
        self.path = path

class FileProgress:
    """Progress tracking for a single file scanning operation"""
    def __init__(self):
        self.stage: str = ""  # parsing, text_insert, multimodal, extract, completed, failed
        self.progress: float = 0.0  # 0-100% within current stage
        
        # Parsing detailed progress (0-100% within parsing stage)
        self.parsing_progress: float = 0.0
        self.parsing_stage: str = ""  # Current parsing stage name (e.g., "Layout Predict")
        self.parsing_stage_progress: float = 0.0  # 0-100% within current stage
        self.parsing_current: int = 0  # Current count within stage
        self.parsing_total: int = 0  # Total count for current stage
        
        # Historical parsing stages tracking (cumulative progress)
        self.parsing_stages_history: list[dict] = []  # List of {stage: str, progress: float}
        self.parsing_cumulative_progress: float = 0.0  # Cumulative progress across all stages (0-100%)
        self.seen_parsing_stages: list[str] = []  # List of stage names seen in order
        
        # Text Insert detailed progress (0-100% within text_insert stage)
        self.text_insert_total: int = 0
        self.text_insert_processed: int = 0
        self.text_insert_progress: float = 0.0
        
        # Multimodal chunk generation progress
        self.multimodal_total: int = 0
        self.multimodal_completed: int = 0
        self.multimodal_progress: float = 0.0  # Multimodal processing (0-40% weight for overall)
        
        # Knowledge construction progress - separate stages
        # Stage 1: Entity extraction
        self.ee_total: int = 0
        self.ee_processed: int = 0
        self.ee_started_chunks: int = 0  # Chunks that started (before LLM call)
        self.ee_progress: float = 0.0  # 0-100%

        # Stage 2: Entity merge (with phase-level progress)
        self.em_total: int = 0
        self.em_processed: int = 0
        self.em_progress: float = 0.0  # 0-100%
        # Phase 1: Process entities
        self.em_phase1_total: int = 0
        self.em_phase1_processed: int = 0
        self.em_phase1_started: int = 0  # Tasks that started (before LLM/embed work)
        self.em_phase1_progress: float = 0.0
        # Phase 2: Process relations
        self.em_phase2_total: int = 0
        self.em_phase2_processed: int = 0
        self.em_phase2_started: int = 0  # Tasks that started (before LLM/embed work)
        self.em_phase2_progress: float = 0.0
        # Phase 3: Update storage
        self.em_phase3_total: int = 0
        self.em_phase3_processed: int = 0
        self.em_phase3_progress: float = 0.0
        
        # Stage 3: Relation merge
        self.rm_total: int = 0
        self.rm_processed: int = 0
        self.rm_progress: float = 0.0  # 0-100%

        # Multimodal knowledge construction progress (after multimodal stage)
        self.in_multimodal_extract: bool = False  # True when in multimodal extract phase
        # Multimodal Entity Extraction
        self.mm_ee_total: int = 0
        self.mm_ee_processed: int = 0
        self.mm_ee_started_chunks: int = 0  # Chunks that started (before LLM call)
        self.mm_ee_progress: float = 0.0
        # Multimodal Entity Merge
        self.mm_em_total: int = 0
        self.mm_em_processed: int = 0
        self.mm_em_progress: float = 0.0
        self.mm_em_phase1_total: int = 0
        self.mm_em_phase1_processed: int = 0
        self.mm_em_phase1_started: int = 0  # Tasks that started (before LLM/embed work)
        self.mm_em_phase1_progress: float = 0.0
        self.mm_em_phase2_total: int = 0
        self.mm_em_phase2_processed: int = 0
        self.mm_em_phase2_started: int = 0  # Tasks that started (before LLM/embed work)
        self.mm_em_phase2_progress: float = 0.0
        self.mm_em_phase3_total: int = 0
        self.mm_em_phase3_processed: int = 0
        self.mm_em_phase3_progress: float = 0.0
        # Multimodal Relation Merge
        self.mm_rm_total: int = 0
        self.mm_rm_processed: int = 0
        self.mm_rm_progress: float = 0.0

        # Model API call progress (granular LLM/VLM/Embed tracking)
        self.llm_calls_started: int = 0      # LLM/VLM API calls started
        self.llm_calls_completed: int = 0    # LLM/VLM API calls completed
        self.embed_calls_started: int = 0    # Embed API calls started
        self.embed_calls_completed: int = 0  # Embed API calls completed

        # Error info (set when stage = "failed")
        self.error: str = ""

class ScanProgress:
    """Progress tracking for scanning operation"""
    def __init__(self):
        self.total_files: int = 0
        self.processed_files: int = 0
        self.failed_files: int = 0
        self.current_file: str = ""

        # Overall progress (0-100%)
        self.overall_progress: float = 0.0

        # Current file detailed progress (0-100% for current file)
        self.current_file_stage: str = ""  # parsing, text_insert, multimodal
        self.current_file_stage_progress: float = 0.0  # 0-100% within current stage

        # All files to be processed (set at scan start)
        self.all_files: list[str] = []

        # Per-file progress tracking
        self.file_progress: dict[str, FileProgress] = {}  # file_path -> FileProgress

class kng:
    rag : RAGAnything = None

    def __init__(self,
                 input_dir: str,
                 data_dir: str,
                 system_prompt: str = None,
                 llm_model_func: callable = None,
                 vision_model_func: callable = None,
                 embedding_func: callable = None,
                 rerank_func: callable = None,
                 exclude_dirs: list[str] = None,
                 exclude_patterns: list[str] = None,
                 enable_image: bool = True,
                 enable_table: bool = True,
                 enable_equation: bool = True,
                 parser: str = None,
                 mineru_api_url: str = None,
                 docling_api_url: str = None,
                 ):
        """Initialize kng instance

        Args:
            input_dir: Input directory for documents to scan
            data_dir: Data directory for storage
            system_prompt: System prompt for RAG response
            llm_model_func: Optional LLM model function. Should return dict with keys:
                           'model', 'api_key', 'base_url'. Called each time LLM is invoked.
            vision_model_func: Optional vision model function. Same return format as llm_model_func.
            embedding_func: Optional embedding model function. Same return format as llm_model_func.
        """
        self.input_dir = input_dir
        self.data_dir = data_dir
        self.exclude_dirs = exclude_dirs or []
        self.exclude_patterns = exclude_patterns or []
        self.enable_image = enable_image
        self.enable_table = enable_table
        self.enable_equation = enable_equation
        self.parser = parser
        self.mineru_api_url = mineru_api_url
        self.docling_api_url = docling_api_url
        
        # Store model function callbacks for dynamic parameter retrieval
        self._llm_model_func = llm_model_func
        self._vision_model_func = vision_model_func
        self._embedding_func = embedding_func
        self._rerank_func = rerank_func
        
        # Cache for last retrieved model parameters (for external access)
        self._last_llm_params = None
        self._last_vision_params = None
        self._last_embedding_params = None
        self._last_rerank_params = None
        
        self.bot_system_prompt: str = ""  # Custom bot system prompt, persisted to status.json
        self._cancel_scan_callback = None  # Set by server to ScanProcessManager.cancel_scan
        self.bot = self._make_bot()
        self.rwlocker = rwlock.RWLockFairD()
        self.scanning = False
        self.last_scan_start_time = 0.
        self.last_scan_end_time = 0.
        self.last_scan_error = None  # Store last scan error message
        self.system_prompt = PROMPTS["rag_response"] if system_prompt is None else system_prompt
        self.scan_progress = ScanProgress()
        self._progress_lock = asyncio.Lock()  # Dedicated lock for progress updates
        self._current_scan_task: asyncio.Task | None = None  # Track current scan task
        self._external_progress_callback = None  # Optional external callback for progress updates
        self._last_scan_config: dict = {}  # Last scan config for persistence/resume

    @property
    def _status_dir(self) -> str:
        return os.path.join(self.data_dir, "kng_status")

    def _serialize_file_progress(self, fp: FileProgress) -> dict:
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
            "in_multimodal_extract": fp.in_multimodal_extract,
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
            "error": fp.error,
        }

    def load_status(self) -> dict | None:
        """Load saved scan status from data-dir/kng_status/status.json.

        Returns the status dict if the file exists and is valid, else None.
        Also restores in-memory state fields (last_scan_start_time, etc.).
        """
        status_file = os.path.join(self._status_dir, "status.json")
        if not os.path.exists(status_file):
            return None
        try:
            with open(status_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            # Restore scalar fields
            self.last_scan_start_time = float(data.get("last_scan_start_time", 0))
            self.last_scan_end_time = float(data.get("last_scan_end_time", 0))
            self.last_scan_error = data.get("scan_error")

            # Restore scan config for auto-resume
            saved_scan_config = data.get("scan_config")
            if saved_scan_config:
                self._last_scan_config = saved_scan_config

            # Restore bot system prompt
            self.bot_system_prompt = data.get("bot_system_prompt", "")

            # Restore scan progress
            prog = data.get("progress")
            if prog:
                sp = self.scan_progress
                sp.total_files = prog.get("total_files", 0)
                sp.processed_files = prog.get("processed_files", 0)
                sp.failed_files = prog.get("failed_files", 0)
                sp.current_file = prog.get("current_file", "")
                sp.overall_progress = prog.get("overall_progress", 0.0)
                sp.current_file_stage = prog.get("current_file_stage", "")
                sp.current_file_stage_progress = prog.get("current_file_stage_progress", 0.0)
                sp.all_files = prog.get("all_files", [])

                # Restore per-file progress
                for path, fp_data in prog.get("file_progress", {}).items():
                    fp = FileProgress()
                    fp.stage = fp_data.get("stage", "")
                    fp.progress = fp_data.get("progress", 0.0)
                    fp.parsing_progress = fp_data.get("parsing_progress", 0.0)
                    fp.parsing_stage = fp_data.get("parsing_stage", "")
                    fp.parsing_stage_progress = fp_data.get("parsing_stage_progress", 0.0)
                    fp.parsing_current = fp_data.get("parsing_current", 0)
                    fp.parsing_total = fp_data.get("parsing_total", 0)
                    fp.parsing_cumulative_progress = fp_data.get("parsing_cumulative_progress", 0.0)
                    fp.parsing_stages_history = fp_data.get("parsing_stages_history", [])
                    fp.text_insert_total = fp_data.get("text_insert_total", 0)
                    fp.text_insert_processed = fp_data.get("text_insert_processed", 0)
                    fp.text_insert_progress = fp_data.get("text_insert_progress", 0.0)
                    fp.multimodal_total = fp_data.get("multimodal_total", 0)
                    fp.multimodal_completed = fp_data.get("multimodal_completed", 0)
                    fp.multimodal_progress = fp_data.get("multimodal_progress", 0.0)
                    fp.ee_total = fp_data.get("ee_total", 0)
                    fp.ee_processed = fp_data.get("ee_processed", 0)
                    fp.ee_progress = fp_data.get("ee_progress", 0.0)
                    fp.em_total = fp_data.get("em_total", 0)
                    fp.em_processed = fp_data.get("em_processed", 0)
                    fp.em_progress = fp_data.get("em_progress", 0.0)
                    fp.em_phase1_total = fp_data.get("em_phase1_total", 0)
                    fp.em_phase1_processed = fp_data.get("em_phase1_processed", 0)
                    fp.em_phase1_progress = fp_data.get("em_phase1_progress", 0.0)
                    fp.em_phase2_total = fp_data.get("em_phase2_total", 0)
                    fp.em_phase2_processed = fp_data.get("em_phase2_processed", 0)
                    fp.em_phase2_progress = fp_data.get("em_phase2_progress", 0.0)
                    fp.em_phase3_total = fp_data.get("em_phase3_total", 0)
                    fp.em_phase3_processed = fp_data.get("em_phase3_processed", 0)
                    fp.em_phase3_progress = fp_data.get("em_phase3_progress", 0.0)
                    fp.rm_total = fp_data.get("rm_total", 0)
                    fp.rm_processed = fp_data.get("rm_processed", 0)
                    fp.rm_progress = fp_data.get("rm_progress", 0.0)
                    fp.in_multimodal_extract = fp_data.get("in_multimodal_extract", False)
                    fp.mm_ee_total = fp_data.get("mm_ee_total", 0)
                    fp.mm_ee_processed = fp_data.get("mm_ee_processed", 0)
                    fp.mm_ee_progress = fp_data.get("mm_ee_progress", 0.0)
                    fp.mm_em_total = fp_data.get("mm_em_total", 0)
                    fp.mm_em_processed = fp_data.get("mm_em_processed", 0)
                    fp.mm_em_progress = fp_data.get("mm_em_progress", 0.0)
                    fp.mm_em_phase1_total = fp_data.get("mm_em_phase1_total", 0)
                    fp.mm_em_phase1_processed = fp_data.get("mm_em_phase1_processed", 0)
                    fp.mm_em_phase1_progress = fp_data.get("mm_em_phase1_progress", 0.0)
                    fp.mm_em_phase2_total = fp_data.get("mm_em_phase2_total", 0)
                    fp.mm_em_phase2_processed = fp_data.get("mm_em_phase2_processed", 0)
                    fp.mm_em_phase2_progress = fp_data.get("mm_em_phase2_progress", 0.0)
                    fp.mm_em_phase3_total = fp_data.get("mm_em_phase3_total", 0)
                    fp.mm_em_phase3_processed = fp_data.get("mm_em_phase3_processed", 0)
                    fp.mm_em_phase3_progress = fp_data.get("mm_em_phase3_progress", 0.0)
                    fp.mm_rm_total = fp_data.get("mm_rm_total", 0)
                    fp.mm_rm_processed = fp_data.get("mm_rm_processed", 0)
                    fp.mm_rm_progress = fp_data.get("mm_rm_progress", 0.0)
                    fp.llm_calls_started = fp_data.get("llm_calls_started", 0)
                    fp.llm_calls_completed = fp_data.get("llm_calls_completed", 0)
                    fp.embed_calls_started = fp_data.get("embed_calls_started", 0)
                    fp.embed_calls_completed = fp_data.get("embed_calls_completed", 0)
                    fp.error = fp_data.get("error", "")
                    sp.file_progress[path] = fp

            logger.info(f"Loaded saved status: scanning={data.get('scanning')}, "
                        f"last_scan_start_time={self.last_scan_start_time}, "
                        f"processed={self.scan_progress.processed_files}/{self.scan_progress.total_files}")
            return data
        except Exception as e:
            logger.warning(f"Failed to load saved status: {e}")
            return None

    def save_status(self):
        """Save current scan status to data-dir/kng_status/status.json"""
        status_dir = self._status_dir
        os.makedirs(status_dir, exist_ok=True)
        status_file = os.path.join(status_dir, "status.json")

        status_data = {
            "scanning": self.scanning,
            "last_scan_start_time": int(self.last_scan_start_time),
            "last_scan_end_time": int(self.last_scan_end_time),
            "scan_error": self.last_scan_error,
            "bot_system_prompt": self.bot_system_prompt,
            "scan_config": {
                "enable_image": self._last_scan_config.get("enable_image", True),
                "enable_table": self._last_scan_config.get("enable_table", True),
                "enable_equation": self._last_scan_config.get("enable_equation", True),
                "parser": self._last_scan_config.get("parser", None),
                "mineru_api_url": self._last_scan_config.get("mineru_api_url", None),
                "docling_api_url": self._last_scan_config.get("docling_api_url", None),
                "skip_entity_extraction": self._last_scan_config.get("skip_entity_extraction", False),
                "is_force": self._last_scan_config.get("is_force", False),
            },
            "progress": {
                "total_files": self.scan_progress.total_files,
                "processed_files": self.scan_progress.processed_files,
                "failed_files": self.scan_progress.failed_files,
                "current_file": self.scan_progress.current_file,
                "overall_progress": self.scan_progress.overall_progress,
                "current_file_stage": self.scan_progress.current_file_stage,
                "current_file_stage_progress": self.scan_progress.current_file_stage_progress,
                "all_files": self.scan_progress.all_files,
                "file_progress": {
                    path: self._serialize_file_progress(fp)
                    for path, fp in self.scan_progress.file_progress.items()
                },
            },
        }

        tmp_file = status_file + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(status_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, status_file)

    # ------------------------------------------------------------------ #
    # File Tags Storage
    # ------------------------------------------------------------------ #

    def _file_tags_path(self) -> str:
        """Return the path to file_tags.json inside the status directory."""
        return os.path.join(self.data_dir, "file_tags.json")

    def load_file_tags(self) -> dict:
        """Load file_tags.json and return the tags dict.

        Returns an empty dict if the file does not exist or is invalid.
        Format: { "relative/path/to/file": ["tag1", "tag2", ...], ... }
        """
        tags_file = self._file_tags_path()
        if not os.path.exists(tags_file):
            return {}
        try:
            with open(tags_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Failed to load file tags: {e}")
            return {}

    def save_file_tags(self, tags_dict: dict) -> None:
        """Save the tags dict to file_tags.json using atomic write.

        Args:
            tags_dict: { "relative/path": ["tag1", "tag2"], ... }
        """
        tags_file = self._file_tags_path()
        os.makedirs(os.path.dirname(tags_file), exist_ok=True)
        tmp_file = tags_file + ".tmp"
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(tags_dict, f, ensure_ascii=False, indent=2)
            os.replace(tmp_file, tags_file)
        except Exception as e:
            logger.error(f"Failed to save file tags: {e}")
            # Clean up tmp file if it exists
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except OSError:
                    pass

    def get_file_tags(self, file_path: str) -> list:
        """Get tags for a specific file.

        Args:
            file_path: Absolute or relative path to the file.
                       If absolute, will be converted to relative path
                       against input_dir.

        Returns:
            List of tag strings for the file, or empty list if none.
        """
        try:
            rel_path = os.path.relpath(file_path, self.input_dir) if os.path.isabs(file_path) else file_path
            rel_path = rel_path.replace("\\", "/")
            tags = self.load_file_tags()
            return tags.get(rel_path, [])
        except Exception as e:
            logger.warning(f"Failed to get file tags for '{file_path}': {e}")
            return []

    def set_file_tags(self, file_path: str, tags: list) -> None:
        """Set tags for a specific file.

        Args:
            file_path: Absolute or relative path to the file.
            tags: List of tag strings to assign.
        """
        try:
            rel_path = os.path.relpath(file_path, self.input_dir) if os.path.isabs(file_path) else file_path
            rel_path = rel_path.replace("\\", "/")
            all_tags = self.load_file_tags()
            all_tags[rel_path] = tags
            self.save_file_tags(all_tags)
        except Exception as e:
            logger.error(f"Failed to set file tags for '{file_path}': {e}")

    def remove_file_tags(self, file_path: str) -> None:
        """Remove tags entry for a specific file.

        Args:
            file_path: Absolute or relative path to the file.
        """
        try:
            rel_path = os.path.relpath(file_path, self.input_dir) if os.path.isabs(file_path) else file_path
            rel_path = rel_path.replace("\\", "/")
            all_tags = self.load_file_tags()
            if rel_path in all_tags:
                del all_tags[rel_path]
                self.save_file_tags(all_tags)
        except Exception as e:
            logger.error(f"Failed to remove file tags for '{file_path}': {e}")

    def rename_file_tags(self, old_path: str, new_path: str) -> None:
        """Move tags from old path to new path (e.g. after file rename/move).

        Args:
            old_path: Original absolute or relative file path.
            new_path: New absolute or relative file path.
        """
        try:
            old_rel = os.path.relpath(old_path, self.input_dir) if os.path.isabs(old_path) else old_path
            new_rel = os.path.relpath(new_path, self.input_dir) if os.path.isabs(new_path) else new_path
            old_rel = old_rel.replace("\\", "/")
            new_rel = new_rel.replace("\\", "/")
            all_tags = self.load_file_tags()
            if old_rel in all_tags:
                all_tags[new_rel] = all_tags.pop(old_rel)
                self.save_file_tags(all_tags)
        except Exception as e:
            logger.error(f"Failed to rename file tags from '{old_path}' to '{new_path}': {e}")

    async def generate_tags_for_file(self, file_path: str) -> list:
        """Generate tags for a file using LLM.

        Reads the file content, asks LLM to generate 3-5 tags, saves and returns them.

        Args:
            file_path: Absolute or relative path to the file.

        Returns:
            List of generated tag strings.
        """
        try:
            # Resolve to absolute path for reading
            if os.path.isabs(file_path):
                abs_path = file_path
            else:
                abs_path = os.path.join(self.input_dir, file_path)

            # Get relative path for storage key
            rel_path = os.path.relpath(abs_path, self.input_dir).replace("\\", "/")

            # Read file content (up to 5000 chars for tag generation)
            content = ""
            ext = os.path.splitext(abs_path)[1].lower()

            if ext in (".txt", ".md", ".py", ".js", ".ts", ".java", ".c", ".cpp",
                       ".go", ".rb", ".php", ".sh", ".bat", ".sql", ".html", ".htm",
                       ".css", ".scss", ".less", ".json", ".xml", ".yaml", ".yml",
                       ".csv", ".log", ".conf", ".ini", ".properties", ".rtf", ".tex"):
                # Text-based files: read directly
                try:
                    with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read(5000)
                except Exception as e:
                    logger.warning(f"Failed to read text file for tag generation: {e}")
                    return []
            elif ext == ".pdf":
                # PDF: try to extract text using available parsers
                try:
                    import fitz  # PyMuPDF
                    doc = fitz.open(abs_path)
                    for page in doc:
                        content += page.get_text()
                        if len(content) >= 5000:
                            content = content[:5000]
                            break
                    doc.close()
                except ImportError:
                    # Fallback: try pdfminer
                    try:
                        from pdfminer.high_level import extract_text
                        content = extract_text(abs_path)[:5000]
                    except Exception:
                        logger.warning("No PDF parser available for tag generation")
                        return []
                except Exception as e:
                    logger.warning(f"Failed to extract PDF text for tag generation: {e}")
                    return []
            elif ext in (".doc", ".docx"):
                try:
                    from docx import Document
                    doc = Document(abs_path)
                    content = "\n".join([p.text for p in doc.paragraphs])[:5000]
                except Exception as e:
                    logger.warning(f"Failed to read docx for tag generation: {e}")
                    return []
            elif ext in (".ppt", ".pptx"):
                try:
                    from pptx import Presentation
                    prs = Presentation(abs_path)
                    texts = []
                    for slide in prs.slides:
                        for shape in slide.shapes:
                            if hasattr(shape, "text"):
                                texts.append(shape.text)
                    content = "\n".join(texts)[:5000]
                except Exception as e:
                    logger.warning(f"Failed to read pptx for tag generation: {e}")
                    return []
            elif ext in (".xls", ".xlsx"):
                try:
                    from openpyxl import load_workbook
                    wb = load_workbook(abs_path, read_only=True)
                    texts = []
                    for ws in wb.worksheets:
                        for row in ws.iter_rows(max_row=50, values_only=True):
                            for cell in row:
                                if cell is not None:
                                    texts.append(str(cell))
                    wb.close()
                    content = "\n".join(texts)[:5000]
                except Exception as e:
                    logger.warning(f"Failed to read xlsx for tag generation: {e}")
                    return []
            else:
                # Unsupported file type for tag generation
                logger.info(f"Unsupported file type '{ext}' for tag generation: {rel_path}")
                return []

            if not content.strip():
                logger.warning(f"Empty content for tag generation: {rel_path}")
                return []

            # Truncate to 5000 chars
            content = content[:5000]

            # Call LLM to generate tags
            model_params = self._get_llm_model_params()
            prompt = (
                "请为以下文档内容生成3到5个简短的中文关键词标签，用于描述文档的主题、领域或类型。"
                "请只返回一个JSON数组，不要包含其他文字。例如：[\"标签1\", \"标签2\", \"标签3\"]\n\n"
                f"文档内容：\n{content}"
            )

            response = await openai_complete_if_cache(
                model_params.get("model"),
                prompt,
                system_prompt="你是一个文档标签生成助手。请根据文档内容生成准确的标签。只返回JSON数组格式。",
                history_messages=[],
                api_key=model_params.get("api_key"),
                base_url=model_params.get("base_url"),
            )

            # Parse LLM response to extract tags
            response_text = response.strip() if response else ""

            # Try to extract JSON array from response
            import re
            tags = []
            # First try direct JSON parse
            try:
                tags = json.loads(response_text)
                if not isinstance(tags, list):
                    tags = []
            except json.JSONDecodeError:
                # Fallback: try to find a JSON array pattern in the response
                match = re.search(r'\[.*?\]', response_text, re.S)
                if match:
                    try:
                        tags = json.loads(match.group(0))
                        if not isinstance(tags, list):
                            tags = []
                    except json.JSONDecodeError:
                        # Last resort: split by comma
                        inner = match.group(0).strip("[]")
                        tags = [t.strip().strip('"').strip("'") for t in inner.split(",") if t.strip()]

            # Ensure all tags are strings
            tags = [str(t) for t in tags if t]

            if not tags:
                logger.warning(f"LLM returned no valid tags for: {rel_path}")
                return []

            # Save tags
            self.set_file_tags(rel_path, tags)
            logger.info(f"Generated {len(tags)} tags for '{rel_path}': {tags}")
            return tags

        except Exception as e:
            logger.error(f"Failed to generate tags for '{file_path}': {e}")
            return []

    def update_bot_system_prompt(self, prompt: str) -> None:
        """Update the bot system prompt, persist it, and write SOUL.md."""
        self.bot_system_prompt = prompt
        self.save_status()
        self._write_soul_md()

    @staticmethod
    def _resolve_file_refs(text: str) -> str:
        """Resolve {{file: path}} template references in system prompt text.
        Each reference is expanded into a guidance block telling the bot how to
        use the referenced file via kng_query_file and kng_file_preview.
        """
        import re
        def _replace(m):
            path = m.group(1).strip()
            return (
                f"**Referenced file: `{path}`**\n"
                f"- Use `kng_query_file(query, file_path=\"{path}\")` to search this file's indexed content.\n"
                f"- Use `kng_file_preview(path=\"{path.lstrip('/')}\")` to view its raw content.\n"
                f"- Prioritize information from this file when relevant to the user's questions.\n"
            )
        return re.sub(r'\{\{file:\s*(.+?)\}\}', _replace, text)

    def _write_soul_md(self) -> None:
        """Write SOUL.md to bot_workspace for nanobot to auto-load as system prompt.
        Resolves {{file: path}} template references into bot guidance blocks.
        """
        workspace = Path(self.data_dir) / "bot_workspace"
        soul_path = workspace / "SOUL.md"
        if self.bot_system_prompt:
            workspace.mkdir(parents=True, exist_ok=True)
            resolved = self._resolve_file_refs(self.bot_system_prompt)
            soul_path.write_text(resolved, encoding="utf-8")
        elif soul_path.exists():
            soul_path.unlink()

    def inject_context_files_to_soul(self, context_files: list[str]) -> None:
        """Temporarily append referenced file instructions to SOUL.md.
        The bot's system prompt (SOUL.md) will include guidance on how to use
        the referenced files, directing the bot's thinking process.
        """
        workspace = Path(self.data_dir) / "bot_workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        soul_path = workspace / "SOUL.md"
        base = self.bot_system_prompt
        file_list = "\n".join(f"- `{f}`" for f in context_files)
        injected = (
            "\n\n## Referenced Files\n\n"
            "The user has referenced specific files for this conversation. "
            "You MUST use these files as the primary source of truth when answering questions.\n\n"
            "### How to use referenced files:\n"
            "1. Use `kng_query_file(query, file_path)` to search within a specific referenced file's indexed content.\n"
            "2. Use `kng_file_preview(path)` to view the raw content of a referenced file.\n"
            "3. When answering about referenced files, prioritize results from those files over general knowledge base results.\n"
            "4. If multiple files are referenced, consider cross-referencing information between them.\n\n"
            f"### Currently referenced files:\n{file_list}\n"
        )
        soul_path.write_text((base or "") + injected, encoding="utf-8")

    def restore_soul_md(self) -> None:
        """Restore SOUL.md to the user's original system prompt."""
        self._write_soul_md()

    async def cancel_scan(self) -> bool:
        """Cancel a running scan. Returns True if a scan was cancelled."""
        if not self.scanning:
            return False
        if self._cancel_scan_callback:
            await self._cancel_scan_callback()
            return True
        # Direct mode (no scan manager)
        self.scanning = False
        if self._current_scan_task:
            self._current_scan_task.cancel()
        return True

    def _get_or_create_file_progress(self, file_path: str) -> FileProgress:
        """Get or create a FileProgress object for a file.
        
        Args:
            file_path: Relative file path
            
        Returns:
            FileProgress object for the file
        """
        if file_path not in self.scan_progress.file_progress:
            self.scan_progress.file_progress[file_path] = FileProgress()
        return self.scan_progress.file_progress[file_path]

    def _get_llm_model_params(self) -> dict:
        """Get LLM model parameters from callback function.

        Returns:
            dict with keys: 'model', 'api_key', 'base_url', 'max_tokens'
        """
        if self._llm_model_func:
            result = self._llm_model_func()
            if result:
                self._last_llm_params = result
                return result
        # Default fallback
        return {"model": None, "api_key": None, "base_url": None, "max_tokens": None}

    def _get_vision_model_params(self) -> dict:
        """Get vision model parameters from callback function.

        Returns:
            dict with keys: 'model', 'api_key', 'base_url', 'max_tokens'
        """
        if self._vision_model_func:
            result = self._vision_model_func()
            if result:
                self._last_vision_params = result
                return result
        # Fallback to LLM model params
        return self._get_llm_model_params()

    def _get_embedding_params(self) -> dict:
        """Get embedding model parameters from callback function.

        Returns:
            dict with keys: 'model', 'api_key', 'base_url', 'max_token_size'
        """
        if self._embedding_func:
            result = self._embedding_func()
            if result:
                self._last_embedding_params = result
                return result
        # Fallback to LLM model params
        return self._get_llm_model_params()

    def _get_rerank_params(self) -> dict:
        """Get rerank model parameters from callback function.

        Returns:
            dict with keys: 'model', 'api_key', 'base_url'
        """
        if self._rerank_func:
            result = self._rerank_func()
            if result:
                self._last_rerank_params = result
                return result
        # Default fallback
        return {"model": None, "api_key": None, "base_url": None}

    # Properties for backward compatibility (external access to model parameters)
    @property
    def api_key(self) -> str | None:
        """Get API key from LLM model params (for backward compatibility)"""
        params = self._get_llm_model_params()
        return params.get("api_key")

    @property
    def base_url(self) -> str | None:
        """Get base URL from LLM model params (for backward compatibility)"""
        params = self._get_llm_model_params()
        return params.get("base_url")

    @property
    def llm_model_name(self) -> str | None:
        """Get LLM model name from LLM model params (for backward compatibility)"""
        params = self._get_llm_model_params()
        return params.get("model")

    @property
    def embed_model_name(self) -> str | None:
        """Get embedding model name from embedding model params (for backward compatibility)"""
        params = self._get_embedding_params()
        return params.get("model")

    @property
    def vlm_model_name(self) -> str | None:
        """Get vision model name from vision model params (for backward compatibility)"""
        params = self._get_vision_model_params()
        return params.get("model")

    @property
    def rerank_model_name(self) -> str | None:
        """Get rerank model name from rerank params (for backward compatibility)"""
        params = self._get_rerank_params()
        return params.get("model")

    async def _reset_lightrag_storage(self, scan_task: asyncio.Task = None):
        """Reset all LightRAG storage namespaces by dropping all data.

        This is necessary for force scan because:
        1. LightRAG uses shared memory (_shared_dicts) that persists across RAG reinitialization
        2. Simply deleting data_dir and reinitializing RAG doesn't clear shared memory
        3. Document IDs are MD5 hashes of content, so same files generate same IDs
        4. Without clearing shared memory, filter_keys() thinks documents already exist
        5. Parse cache also needs to be cleared to avoid skipping parsing step

        Args:
            scan_task: Optional scan task to wait for completion before resetting

        This method drops all storage namespaces to ensure a completely fresh start.
        """
        if self.rag is None or self.rag.lightrag is None:
            logger.debug("No LightRAG instance to reset storage")
            return

        # Wait for any existing scan task to complete before resetting storage
        # This is critical to avoid deadlocks where:
        # - The monitoring task (monitor_knowledge_construction) is still accessing shared memory
        # - We try to clear/drop the same shared memory, causing a lock contention
        if scan_task is not None and not scan_task.done():
            logger.info("Waiting for previous scan task to complete before resetting storage...")
            try:
                await asyncio.wait_for(scan_task, timeout=300.0)  # 5 minute timeout
                logger.info("Previous scan task completed, proceeding with storage reset")
            except asyncio.TimeoutError:
                logger.warning("Timeout waiting for previous scan task, cancelling it...")
                scan_task.cancel()
                try:
                    await scan_task
                except asyncio.CancelledError:
                    logger.info("Previous scan task cancelled successfully")
                except Exception as e:
                    logger.warning(f"Error cancelling previous scan task: {e}")
            except Exception as e:
                logger.warning(f"Error waiting for previous scan task: {e}")

        lightrag = self.rag.lightrag
        logger.info("Resetting all LightRAG storage namespaces...")

        # Check parse_cache status before reset
        has_parse_cache = hasattr(self.rag, 'parse_cache') and self.rag.parse_cache is not None
        logger.info(f"RAG parse_cache initialized: {has_parse_cache}")

        # List of all storage namespaces to reset (including RAGAnything's parse_cache)
        from lightrag.namespace import NameSpace
        namespaces = [
            NameSpace.KV_STORE_FULL_DOCS,
            NameSpace.KV_STORE_TEXT_CHUNKS,
            NameSpace.KV_STORE_LLM_RESPONSE_CACHE,
            NameSpace.KV_STORE_FULL_ENTITIES,
            NameSpace.KV_STORE_FULL_RELATIONS,
            NameSpace.KV_STORE_ENTITY_CHUNKS,
            NameSpace.KV_STORE_RELATION_CHUNKS,
            NameSpace.VECTOR_STORE_ENTITIES,
            NameSpace.VECTOR_STORE_RELATIONSHIPS,
            NameSpace.VECTOR_STORE_CHUNKS,
            NameSpace.GRAPH_STORE_CHUNK_ENTITY_RELATION,
            NameSpace.DOC_STATUS,
            "parse_cache",  # RAGAnything's parsing result cache
        ]

        # Step 1: Clear shared memory FIRST
        # This is critical to avoid deadlocks
        cleared_shared_count = 0
        try:
            from lightrag.kg.shared_storage import get_internal_lock, _shared_dicts
            async with get_internal_lock():
                if _shared_dicts is not None:
                    workspace = ""  # Default workspace
                    for namespace in namespaces:
                        final_namespace = f"{workspace}:{namespace}" if workspace else namespace
                        if final_namespace in _shared_dicts:
                            _shared_dicts[final_namespace].clear()
                            cleared_shared_count += 1
                            logger.debug(f"Cleared shared memory for namespace: {final_namespace}")
            logger.info(f"Cleared {cleared_shared_count} namespaces from shared memory")
        except Exception as e:
            logger.warning(f"Error clearing shared memory: {e}")

        # Step 2: Delete storage files directly to avoid deadlocks in drop()
        # The drop() method calls index_done_callback() which can cause deadlocks
        # By deleting files directly and clearing in-memory data, we achieve the same result
        deleted_count = 0
        failed_count = 0
        
        for namespace in namespaces:
            try:
                storage = None
                file_path = None
                
                if namespace == "parse_cache":
                    # RAGAnything's parse cache
                    if has_parse_cache and self.rag.parse_cache:
                        storage = self.rag.parse_cache
                        file_path = getattr(storage, '_file_name', None)
                        logger.info(f"Deleting parse_cache file: {file_path}")
                else:
                    storage_map = {
                        NameSpace.KV_STORE_FULL_DOCS: lightrag.full_docs,
                        NameSpace.KV_STORE_TEXT_CHUNKS: lightrag.text_chunks,
                        NameSpace.KV_STORE_LLM_RESPONSE_CACHE: lightrag.llm_response_cache,
                        NameSpace.KV_STORE_FULL_ENTITIES: lightrag.full_entities,
                        NameSpace.KV_STORE_FULL_RELATIONS: lightrag.full_relations,
                        NameSpace.KV_STORE_ENTITY_CHUNKS: lightrag.entity_chunks,
                        NameSpace.KV_STORE_RELATION_CHUNKS: lightrag.relation_chunks,
                        NameSpace.VECTOR_STORE_ENTITIES: lightrag.entities_vdb,
                        NameSpace.VECTOR_STORE_RELATIONSHIPS: lightrag.relationships_vdb,
                        NameSpace.VECTOR_STORE_CHUNKS: lightrag.chunks_vdb,
                        NameSpace.GRAPH_STORE_CHUNK_ENTITY_RELATION: lightrag.chunk_entity_relation_graph,
                        NameSpace.DOC_STATUS: lightrag.doc_status,
                    }
                    storage = storage_map.get(namespace)
                    file_path = getattr(storage, '_file_name', getattr(storage, '_client_file_name', None))
                
                if file_path and os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                        logger.debug(f"Deleted file: {file_path}")
                        deleted_count += 1
                    except Exception as e:
                        logger.warning(f"Failed to delete file {file_path}: {e}")
                        failed_count += 1
                
                # Clear in-memory data if storage exists
                if storage:
                    try:
                        # Clear _data attribute if it exists
                        if hasattr(storage, '_data') and storage._data is not None:
                            if hasattr(storage._data, 'clear'):
                                storage._data.clear()
                            elif hasattr(storage._data, '_getvalue'):
                                # Multiprocess manager dict
                                storage._data.clear()
                        logger.debug(f"Cleared in-memory data for namespace: {namespace}")
                    except Exception as e:
                        logger.warning(f"Failed to clear in-memory data for {namespace}: {e}")
                        
            except Exception as e:
                logger.warning(f"Error processing namespace {namespace}: {e}")
                failed_count += 1

        logger.info(f"Deleted {deleted_count} storage files, {failed_count} failed")
        logger.info("All LightRAG storage namespaces have been reset")

    async def _clear_lightrag_memory_for_reload(self):
        """Discard stale server-side storage state without touching disk."""
        from lightrag.kg.shared_storage import reset_storage_namespaces_for_reload
        from lightrag.namespace import NameSpace

        namespaces = [
            NameSpace.KV_STORE_FULL_DOCS,
            NameSpace.KV_STORE_TEXT_CHUNKS,
            NameSpace.KV_STORE_LLM_RESPONSE_CACHE,
            NameSpace.KV_STORE_FULL_ENTITIES,
            NameSpace.KV_STORE_FULL_RELATIONS,
            NameSpace.KV_STORE_ENTITY_CHUNKS,
            NameSpace.KV_STORE_RELATION_CHUNKS,
            NameSpace.VECTOR_STORE_ENTITIES,
            NameSpace.VECTOR_STORE_RELATIONSHIPS,
            NameSpace.VECTOR_STORE_CHUNKS,
            NameSpace.GRAPH_STORE_CHUNK_ENTITY_RELATION,
            NameSpace.DOC_STATUS,
            "parse_cache",
        ]
        await reset_storage_namespaces_for_reload(namespaces, workspace="")
        logger.info(
            "Cleared %d in-memory storage namespaces before disk reload",
            len(namespaces),
        )

    async def init(self, is_lock: bool = True):
        """Initialize RAGAnything

        Args:
            is_lock: If True, acquire lock internally. If False, caller must hold the lock.
        """
        # Only acquire lock if requested (for external calls that don't hold lock)
        if is_lock:
            lock_context = self.rwlocker.gen_wlock()
        else:
            # Create a dummy context manager that does nothing
            from contextlib import nullcontext
            lock_context = nullcontext()

        with lock_context:
            if self.rag is not None:
                return

            try:
                # Create RAGAnything configuration
                config = RAGAnythingConfig(
                    working_dir=os.path.join(self.data_dir, "kng_storage"),
                    parser=self.parser or "hybrid",
                    parse_method="auto",
                    enable_image_processing=self.enable_image,
                    enable_table_processing=self.enable_table,
                    enable_equation_processing=self.enable_equation,
                    mineru_api_url=self.mineru_api_url or "",
                    docling_api_url=self.docling_api_url or "",
                    use_full_path=False,
                )

                # Define LLM model function - uses callback for dynamic parameters
                def llm_model_func(prompt, system_prompt=None, history_messages=[], **kwargs):
                    # Get model parameters from callback dynamically
                    model_params = self._get_llm_model_params()
                    return openai_complete_if_cache(
                        model_params.get("model"),
                        prompt,
                        system_prompt=system_prompt,
                        history_messages=history_messages,
                        api_key=model_params.get("api_key"),
                        base_url=model_params.get("base_url"),
                        **kwargs,
                    )

                # Define vision model function for image processing - uses callback for dynamic parameters
                def vision_model_func(
                    prompt, system_prompt=None, history_messages=[], image_data=None, messages=None, **kwargs
                ):
                    # Get model parameters from callback dynamically
                    model_params = self._get_vision_model_params()
                    
                    if image_data is not None:
                        return openai_complete_if_cache(
                            model_params.get("model"),
                            "",
                            system_prompt=None,
                            messages=[
                                {"role": "system", "content": system_prompt}
                                if system_prompt
                                else None,
                                {
                                    "role": "user",
                                    "content": [
                                        {"type": "text", "text": prompt},
                                        {
                                            "type": "image_url",
                                            "image_url": {
                                                "url": f"data:image/jpeg;base64,{image_data}"
                                            },
                                        },
                                    ],
                                }
                                if image_data
                                else {"role": "user", "content": prompt},
                            ],
                            api_key=model_params.get("api_key"),
                            base_url=model_params.get("base_url"),
                            **kwargs,
                        )

                    if messages is not None:
                        return openai_complete_if_cache(
                            model_params.get("model"),
                            "",
                            system_prompt=None,
                            messages=messages,
                            api_key=model_params.get("api_key"),
                            base_url=model_params.get("base_url"),
                            **kwargs,
                        )
                    else:
                        return llm_model_func(prompt, system_prompt, history_messages, **kwargs)

                # Define embedding function - uses callback for dynamic parameters
                async def _embedding_func(texts: list[str], max_token_size: int = None) -> np.ndarray:
                    # Get model parameters from callback dynamically
                    model_params = self._get_embedding_params()
                    return await openai_embed.func(
                        texts,
                        model=model_params.get("model"),
                        api_key=model_params.get("api_key"),
                        base_url=model_params.get("base_url"),
                        max_token_size=max_token_size,
                    )

                # Define rerank model function - uses callback for dynamic parameters
                from lightrag.rerank import siliconflow_rerank
                async def rerank_model_func(query: str, documents: list[str], top_n: int = None):
                    model_params = self._get_rerank_params()
                    rerank_base_url = (model_params.get("base_url") or "https://api.siliconflow.cn/v1").rstrip("/") + "/rerank"
                    return await siliconflow_rerank(
                        query=query,
                        documents=documents,
                        top_n=top_n,
                        api_key=model_params.get("api_key"),
                        base_url=rerank_base_url,
                        model=model_params.get("model") or "BAAI/bge-reranker-v2-m3",
                    )

                # Read embedding max_token_size from callback, fallback to 8192
                embed_params = self._get_embedding_params()
                embed_max_token_size = embed_params.get("max_token_size") or 8192

                # Wrap embedding function with attributes
                embedding_func = wrap_embedding_func_with_attrs(
                    embedding_dim=1024,
                    max_token_size=embed_max_token_size,
                    model_name=embed_params.get("model") or "default"
                )(_embedding_func)

                # Initialize RAGAnything with new dataclass structure
                # chunk_token_size must not exceed embedding model's max_token_size,
                # otherwise chunks will exceed the embedding context window and fail
                rag = RAGAnything(
                    config=config,
                    llm_model_func=llm_model_func,
                    vision_model_func=vision_model_func,
                    embedding_func=embedding_func,
                    lightrag_kwargs={
                        "chunk_token_size": 1200,
                        "rerank_model_func": rerank_model_func,
                        "vector_storage": os.getenv(
                            "KNG_VECTOR_STORAGE", "NanoVectorDBStorage"
                        ),
                    },
                )

                init_result = await rag._ensure_lightrag_initialized()
                if not init_result.get("success"):
                    raise Exception(f"LightRAG initialization failed: {init_result.get('error', 'unknown error')}")
                self.rag = rag

            except Exception as e:
                logger.error(f"Error processing with RAG: {str(e)}")
                import traceback
                logger.error(traceback.format_exc())
                raise e
    
    def get_scanning_status(self) -> tuple[bool, float, float]:
        """Get the scanning status"""
        with self.rwlocker.gen_rlock():
            return self.scanning, self.last_scan_start_time, self.last_scan_end_time

    def get_scanning_status_with_error(self) -> tuple[bool, float, float, str | None]:
        """Get the scanning status with error information"""
        with self.rwlocker.gen_rlock():
            return self.scanning, self.last_scan_start_time, self.last_scan_end_time, self.last_scan_error

    async def get_scan_progress(self) -> ScanProgress:
        """Get the current scan progress"""
        async with self._progress_lock:
            # Return a copy to avoid race conditions
            progress = ScanProgress()
            progress.total_files = self.scan_progress.total_files
            progress.processed_files = self.scan_progress.processed_files
            progress.failed_files = self.scan_progress.failed_files
            progress.current_file = self.scan_progress.current_file
            progress.overall_progress = self.scan_progress.overall_progress
            # Current file detailed progress
            progress.current_file_stage = self.scan_progress.current_file_stage
            progress.current_file_stage_progress = self.scan_progress.current_file_stage_progress
            # Per-file progress: full detail for in-progress, slim for completed/failed
            progress.file_progress = {}
            for path, fp in self.scan_progress.file_progress.items():
                if fp.stage in ("completed", "failed"):
                    slim = FileProgress()
                    slim.stage = fp.stage
                    slim.progress = fp.progress
                    progress.file_progress[path] = slim
                else:
                    progress.file_progress[path] = fp
            return progress

    async def _run_scan_task(self, wlock):
        """Run the scan task in background and clean up after completion"""
        from lightrag.utils import set_llm_call_hooks, clear_llm_call_hooks
        try:
            # Convert absolute file path to relative path for progress tracking
            input_dir_path = Path(self.input_dir)

            # Get pipeline status for monitoring entity extraction progress
            from lightrag.kg.shared_storage import get_namespace_data
            pipeline_status = await get_namespace_data("pipeline_status")

            # Set up model call hooks for LLM/VLM/Embed progress tracking
            _model_calls_lock = asyncio.Lock()

            async def llm_before_hook(call_type: str):
                async with _model_calls_lock:
                    mc = pipeline_status.get("model_calls_progress", {})
                    if call_type == "llm":
                        mc["llm_started"] = mc.get("llm_started", 0) + 1
                    elif call_type == "embed":
                        mc["embed_started"] = mc.get("embed_started", 0) + 1
                    pipeline_status["model_calls_progress"] = mc

            async def llm_after_hook(call_type: str):
                async with _model_calls_lock:
                    mc = pipeline_status.get("model_calls_progress", {})
                    if call_type == "llm":
                        mc["llm_completed"] = mc.get("llm_completed", 0) + 1
                    elif call_type == "embed":
                        mc["embed_completed"] = mc.get("embed_completed", 0) + 1
                    pipeline_status["model_calls_progress"] = mc

            set_llm_call_hooks(before_hook=llm_before_hook, after_hook=llm_after_hook)

            # Start background task to monitor entity extraction and merge progress
            async def monitor_knowledge_construction():
                """Background task to continuously monitor knowledge construction progress"""
                last_ee_processed = 0
                last_ee_total = 0
                last_em_processed = 0
                last_rm_processed = 0
                last_current_file = ""
                kc_data_cleared = True  # Track if KC data in pipeline_status has been cleared

                while self.scanning:
                    try:
                        await asyncio.sleep(0.5)  # Check every 500ms

                        # Check if current file changed
                        async with self._progress_lock:
                            current_file = self.scan_progress.current_file

                            if current_file and current_file != last_current_file:
                                # Remove completed (non-failed) file's progress
                                if last_current_file and last_current_file in self.scan_progress.file_progress:
                                    if self.scan_progress.file_progress[last_current_file].stage != "failed":
                                        del self.scan_progress.file_progress[last_current_file]
                                        logger.debug(f"Cleared progress history for completed file: {last_current_file}")

                                # New file started - create new FileProgress and reset all progress
                                if current_file:
                                    file_progress = self._get_or_create_file_progress(current_file)
                                    # Reset all progress for new file
                                    file_progress.parsing_progress = 0
                                    file_progress.parsing_stage = ""
                                    file_progress.parsing_stage_progress = 0
                                    file_progress.parsing_current = 0
                                    file_progress.parsing_total = 0
                                    file_progress.text_insert_total = 0
                                    file_progress.text_insert_processed = 0
                                    file_progress.text_insert_progress = 0
                                    file_progress.multimodal_total = 0
                                    file_progress.multimodal_completed = 0
                                    file_progress.multimodal_progress = 0
                                    # Clear KC progress immediately to avoid showing previous file's data
                                    file_progress.ee_total = 0
                                    file_progress.ee_processed = 0
                                    file_progress.ee_progress = 0
                                    file_progress.em_total = 0
                                    file_progress.em_processed = 0
                                    file_progress.em_progress = 0
                                    file_progress.em_phase1_total = 0
                                    file_progress.em_phase1_processed = 0
                                    file_progress.em_phase1_progress = 0
                                    file_progress.em_phase2_total = 0
                                    file_progress.em_phase2_processed = 0
                                    file_progress.em_phase2_progress = 0
                                    file_progress.em_phase3_total = 0
                                    file_progress.em_phase3_processed = 0
                                    file_progress.em_phase3_progress = 0
                                    file_progress.rm_total = 0
                                    file_progress.rm_processed = 0
                                    file_progress.rm_progress = 0
                                    # Clear multimodal KC progress
                                    file_progress.in_multimodal_extract = False
                                    file_progress.mm_ee_total = 0
                                    file_progress.mm_ee_processed = 0
                                    file_progress.mm_ee_progress = 0
                                    file_progress.mm_em_total = 0
                                    file_progress.mm_em_processed = 0
                                    file_progress.mm_em_progress = 0
                                    file_progress.mm_em_phase1_total = 0
                                    file_progress.mm_em_phase1_processed = 0
                                    file_progress.mm_em_phase1_progress = 0
                                    file_progress.mm_em_phase2_total = 0
                                    file_progress.mm_em_phase2_processed = 0
                                    file_progress.mm_em_phase2_progress = 0
                                    file_progress.mm_em_phase3_total = 0
                                    file_progress.mm_em_phase3_processed = 0
                                    file_progress.mm_em_phase3_progress = 0
                                    file_progress.mm_rm_total = 0
                                    file_progress.mm_rm_processed = 0
                                    file_progress.mm_rm_progress = 0
                                    # Reset model API call counters
                                    file_progress.llm_calls_started = 0
                                    file_progress.llm_calls_completed = 0
                                    file_progress.embed_calls_started = 0
                                    file_progress.embed_calls_completed = 0
                                    # Reset pipeline_status model call counters for new file
                                    # Use _model_calls_lock to prevent race with concurrent hook updates
                                    if _model_calls_lock:
                                        async def _reset_model_calls():
                                            async with _model_calls_lock:
                                                pipeline_status["model_calls_progress"] = {
                                                    "llm_started": 0, "llm_completed": 0,
                                                    "embed_started": 0, "embed_completed": 0,
                                                }
                                        await _reset_model_calls()
                                    else:
                                        pipeline_status["model_calls_progress"] = {
                                            "llm_started": 0, "llm_completed": 0,
                                            "embed_started": 0, "embed_completed": 0,
                                        }
                                    # Mark that we need to wait for KC data to be cleared
                                    kc_data_cleared = False
                                    # Reset last tracked values
                                    last_ee_processed = 0
                                    last_ee_total = 0
                                    last_em_processed = 0
                                    last_rm_processed = 0
                                    last_current_file = current_file
                                    logger.debug(f"Reset all progress for new file: {current_file}")

                        if pipeline_status:
                            updated = False
                            has_kc_data = ("entity_extraction_progress" in pipeline_status or
                                          "entity_merge_progress" in pipeline_status or
                                          "relation_merge_progress" in pipeline_status)

                            # If KC data is cleared from pipeline_status, mark it
                            if not has_kc_data:
                                kc_data_cleared = True
                            # Also clear when entering extract stage (multimodal path may not have text_insert)
                            if self.scan_progress.current_file_stage == 'extract':
                                kc_data_cleared = True

                            # Get current file's FileProgress for updates
                            async with self._progress_lock:
                                current_file = self.scan_progress.current_file
                                file_progress = self._get_or_create_file_progress(current_file) if current_file else None

                            # Monitor text insert progress from pipeline_status
                            # Only update when current file is in text_insert stage
                            if (self.scan_progress.current_file_stage == 'text_insert' and
                                "batchs" in pipeline_status and "cur_batch" in pipeline_status):
                                text_insert_total = pipeline_status.get("batchs", 0)
                                text_insert_processed = pipeline_status.get("cur_batch", 0)

                                # Update progress (cur_batch is global, but we only show when in text_insert stage)
                                if text_insert_total > 0:
                                    async with self._progress_lock:
                                        if file_progress:
                                            file_progress.text_insert_total = text_insert_total
                                            file_progress.text_insert_processed = text_insert_processed
                                            file_progress.text_insert_progress = (text_insert_processed / text_insert_total * 100) if text_insert_total > 0 else 0
                                    logger.debug(f"Text insert: {text_insert_processed}/{text_insert_total} ({file_progress.text_insert_progress:.1f}%)")
                                    updated = True
                                # Mark KC data as cleared when text insert is complete (cur_batch >= batchs)
                                # This allows entity extraction progress to be shown after text insert
                                elif text_insert_processed > 0 and text_insert_processed >= text_insert_total:
                                    kc_data_cleared = True
                                    logger.debug(f"Text insert complete, marking KC data as cleared for entity extraction")

                            # Monitor entity extraction progress (Stage 1) - only after KC data is cleared
                            # Also allow if entity extraction progress appears during text_insert or extract (multimodal) stage
                            if "entity_extraction_progress" in pipeline_status and (kc_data_cleared or self.scan_progress.current_file_stage in ('text_insert', 'extract')):
                                ee_progress = pipeline_status["entity_extraction_progress"]
                                ee_total = ee_progress.get("total_chunks", 0)
                                ee_processed = ee_progress.get("processed_chunks", 0)
                                ee_started = ee_progress.get("started_chunks", 0)

                                # Use started_chunks for forward-moving progress (before LLM call)
                                ee_raw = max(ee_started, ee_processed) if ee_started > 0 else ee_processed
                                # Clamp to not exceed total (can happen due to pipeline_status read non-atomicity)
                                ee_display = min(ee_raw, ee_total) if ee_total > 0 else ee_raw

                                # Update progress if total changed (new file/stage) or processed changed
                                if ee_total > 0 and (ee_display != last_ee_processed or ee_total != last_ee_total):
                                    updated = True
                                    last_ee_processed = ee_display
                                    last_ee_total = ee_total
                                    ee_pct = (ee_display / ee_total * 100) if ee_total > 0 else 0
                                    async with self._progress_lock:
                                        if file_progress:
                                            if file_progress.in_multimodal_extract:
                                                file_progress.mm_ee_total = ee_total
                                                file_progress.mm_ee_processed = ee_display
                                                file_progress.mm_ee_started_chunks = ee_started
                                                file_progress.mm_ee_progress = ee_pct
                                            else:
                                                file_progress.ee_total = ee_total
                                                file_progress.ee_processed = ee_display
                                                file_progress.ee_started_chunks = ee_started
                                                file_progress.ee_progress = ee_pct
                                    logger.debug(f"Entity extraction: {ee_display}/{ee_total} ({ee_pct:.1f}%), multimodal={file_progress.in_multimodal_extract if file_progress else '?'}")

                            # Monitor entity merge progress (Stage 2) - only after KC data is cleared
                            # Also allow during text_insert or extract (multimodal) stage
                            if "entity_merge_progress" in pipeline_status and (kc_data_cleared or self.scan_progress.current_file_stage in ('text_insert', 'extract')):
                                em_progress = pipeline_status["entity_merge_progress"]
                                em_total = em_progress.get("total", 0)
                                em_phase = em_progress.get("phase", "phase1")
                                em_phase1_total = em_progress.get("phase1_total", 0)
                                em_phase1_processed = em_progress.get("phase1_processed", 0)
                                em_phase1_started = em_progress.get("phase1_started", 0)
                                em_phase2_total = em_progress.get("phase2_total", 0)
                                em_phase2_processed = em_progress.get("phase2_processed", 0)
                                em_phase2_started = em_progress.get("phase2_started", 0)
                                em_phase3_total = em_progress.get("phase3_total", 0)
                                em_phase3_processed = em_progress.get("phase3_processed", 0)

                                # Use started counters for forward-moving progress (before LLM/embed work)
                                p1_raw = max(em_phase1_started, em_phase1_processed) if em_phase1_started > 0 else em_phase1_processed
                                p2_raw = max(em_phase2_started, em_phase2_processed) if em_phase2_started > 0 else em_phase2_processed
                                # Clamp to not exceed total (can happen due to pipeline_status read non-atomicity)
                                p1_display = min(p1_raw, em_phase1_total) if em_phase1_total > 0 else p1_raw
                                p2_display = min(p2_raw, em_phase2_total) if em_phase2_total > 0 else p2_raw
                                em_display = p1_display + p2_display + em_phase3_processed
                                # em_total from operate.py = phase1_total + phase2_total (no phase3)
                                # em_display includes phase3, so add phase3_total for consistent percentage
                                em_total_for_pct = em_total + em_phase3_total

                                if em_total > 0 and em_display != last_em_processed:
                                    updated = True
                                    last_em_processed = em_display
                                    em_pct = (em_display / em_total_for_pct * 100) if em_total_for_pct > 0 else 0
                                    p1_pct = (p1_display / em_phase1_total * 100) if em_phase1_total > 0 else 0
                                    p2_pct = (p2_display / em_phase2_total * 100) if em_phase2_total > 0 else 0
                                    p3_pct = (em_phase3_processed / em_phase3_total * 100) if em_phase3_total > 0 else 0
                                    async with self._progress_lock:
                                        if file_progress:
                                            if file_progress.in_multimodal_extract:
                                                file_progress.mm_em_total = em_total_for_pct
                                                file_progress.mm_em_processed = em_display
                                                file_progress.mm_em_progress = em_pct
                                                file_progress.mm_em_phase1_total = em_phase1_total
                                                file_progress.mm_em_phase1_processed = p1_display
                                                file_progress.mm_em_phase1_started = em_phase1_started
                                                file_progress.mm_em_phase1_progress = p1_pct
                                                file_progress.mm_em_phase2_total = em_phase2_total
                                                file_progress.mm_em_phase2_processed = p2_display
                                                file_progress.mm_em_phase2_started = em_phase2_started
                                                file_progress.mm_em_phase2_progress = p2_pct
                                                file_progress.mm_em_phase3_total = em_phase3_total
                                                file_progress.mm_em_phase3_processed = em_phase3_processed
                                                file_progress.mm_em_phase3_progress = p3_pct
                                            else:
                                                file_progress.em_total = em_total_for_pct
                                                file_progress.em_processed = em_display
                                                file_progress.em_progress = em_pct
                                                file_progress.em_phase1_total = em_phase1_total
                                                file_progress.em_phase1_processed = p1_display
                                                file_progress.em_phase1_started = em_phase1_started
                                                file_progress.em_phase1_progress = p1_pct
                                                file_progress.em_phase2_total = em_phase2_total
                                                file_progress.em_phase2_processed = p2_display
                                                file_progress.em_phase2_started = em_phase2_started
                                                file_progress.em_phase2_progress = p2_pct
                                                file_progress.em_phase3_total = em_phase3_total
                                                file_progress.em_phase3_processed = em_phase3_processed
                                                file_progress.em_phase3_progress = p3_pct
                                    logger.debug(f"Entity merge: {em_display}/{em_total} ({em_pct:.1f}%), phase={em_phase}, multimodal={file_progress.in_multimodal_extract if file_progress else '?'}")

                            # Monitor relation merge progress (Stage 3) - only after KC data is cleared
                            # Also allow during text_insert or extract (multimodal) stage
                            if "relation_merge_progress" in pipeline_status and (kc_data_cleared or self.scan_progress.current_file_stage in ('text_insert', 'extract')):
                                rm_progress = pipeline_status["relation_merge_progress"]
                                rm_total = rm_progress.get("total", 0)
                                rm_processed = rm_progress.get("processed", 0)

                                if rm_total > 0 and rm_processed != last_rm_processed:
                                    updated = True
                                    last_rm_processed = rm_processed
                                    rm_pct = (rm_processed / rm_total * 100) if rm_total > 0 else 0
                                    async with self._progress_lock:
                                        if file_progress:
                                            if file_progress.in_multimodal_extract:
                                                file_progress.mm_rm_total = rm_total
                                                file_progress.mm_rm_processed = rm_processed
                                                file_progress.mm_rm_progress = rm_pct
                                            else:
                                                file_progress.rm_total = rm_total
                                                file_progress.rm_processed = rm_processed
                                                file_progress.rm_progress = rm_pct
                                    logger.debug(f"Relation merge: {rm_processed}/{rm_total} ({rm_pct:.1f}%), multimodal={file_progress.in_multimodal_extract if file_progress else '?'}")

                            # Monitor model API call progress (LLM/VLM/Embed)
                            if "model_calls_progress" in pipeline_status:
                                mc = pipeline_status["model_calls_progress"]
                                async with self._progress_lock:
                                    if file_progress:
                                        file_progress.llm_calls_started = mc.get("llm_started", 0)
                                        file_progress.llm_calls_completed = min(mc.get("llm_completed", 0), mc.get("llm_started", 0))
                                        file_progress.embed_calls_started = mc.get("embed_started", 0)
                                        file_progress.embed_calls_completed = min(mc.get("embed_completed", 0), mc.get("embed_started", 0))

                            if updated and file_progress:
                                # Track text and multimodal LightRAG work separately.
                                # Starting the second path must not lower file progress.
                                text_extract_progress = (
                                    file_progress.ee_progress * 0.4
                                    + file_progress.em_progress * 0.4
                                    + file_progress.rm_progress * 0.2
                                )
                                mm_extract_progress = (
                                    file_progress.mm_ee_progress * 0.4
                                    + file_progress.mm_em_progress * 0.4
                                    + file_progress.mm_rm_progress * 0.2
                                )
                                active_stage = self.scan_progress.current_file_stage
                                mapped_progress = None

                                if active_stage == "text_insert" and (
                                    file_progress.ee_total > 0
                                    or file_progress.em_total > 0
                                    or file_progress.rm_total > 0
                                ):
                                    # Reserve 70-100% for multimodal work only when
                                    # the document actually contains multimodal items.
                                    text_end = 70.0 if file_progress.multimodal_total > 0 else 98.0
                                    mapped_progress = 50.0 + (
                                        text_extract_progress / 100.0
                                    ) * (text_end - 50.0)
                                elif active_stage in ("multimodal", "extract"):
                                    if (
                                        file_progress.mm_ee_total > 0
                                        or file_progress.mm_em_total > 0
                                        or file_progress.mm_rm_total > 0
                                    ):
                                        mapped_progress = 90.0 + (
                                            mm_extract_progress / 100.0
                                        ) * 9.0
                                    elif active_stage == "extract":
                                        mapped_progress = 90.0 + (
                                            text_extract_progress / 100.0
                                        ) * 9.0

                                if mapped_progress is not None:
                                    async with self._progress_lock:
                                        file_progress.progress = max(
                                            file_progress.progress,
                                            min(99.0, mapped_progress),
                                        )
                                    logger.debug(
                                        "KC progress: text=%.1f%%, multimodal=%.1f%%, "
                                        "stage=%s, file=%.1f%%",
                                        text_extract_progress,
                                        mm_extract_progress,
                                        active_stage,
                                        file_progress.progress,
                                    )
                    except Exception as e:
                        logger.debug(f"Error monitoring knowledge construction: {e}")
                        await asyncio.sleep(1)

            # Start monitoring task
            monitor_task = asyncio.create_task(monitor_knowledge_construction())
            
            # Start periodic external callback task to ensure progress is reported even during extract phase
            async def periodic_external_callback():
                """Periodically call external callback to report progress updates and save status"""
                try:
                    while self.scanning and self._external_progress_callback is not None:
                        await asyncio.sleep(1.0)  # Report every 1 second
                        try:
                            progress_copy = await self.get_scan_progress()
                            await self._external_progress_callback(progress_copy)
                            self.save_status()
                        except Exception as e:
                            logger.error(f"Error in periodic external callback: {e}")
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    logger.error(f"Periodic external callback task error: {e}")
            
            periodic_callback_task = asyncio.create_task(periodic_external_callback())

            # 执行实际的异步处理
            async def progress_callback(
                total: int = 0,
                processed: int = 0,
                failed: int = 0,
                current_file: str = "",
                # Current file stage information
                current_file_stage: str = "",  # parsing, text_insert, multimodal, completed
                current_file_stage_progress: float = 0.0,  # 0-100% within current stage
                # Parsing progress (0-100% within parsing stage)
                parsing_current: int = 0,
                parsing_total: int = 0,
                # Parsing stage information
                parsing_stage: str = "",  # Current stage name (e.g., "Layout Predict")
                parsing_stage_progress: float = 0.0,  # Current stage progress (0-100%)
                parsing_cumulative_progress: float = 0.0,  # Cumulative progress across all stages (0-100%)
                # Multimodal chunk generation progress (0-40%)
                multimodal_completed: int = 0,
                multimodal_total: int = 0,
                # Stage information
                stage: str = "",
                # Per-file progress
                file_progress: dict = None,
                file_error: str = "",
                error: str = "",
                # All files to process (set once at scan start)
                all_files: list = None,
            ):
                """Callback to update scan progress with detailed stage information"""
                # Check if scan has been cancelled
                if not self.scanning:
                    logger.info("Scan cancelled, stopping processing")
                    raise asyncio.CancelledError("Scan cancelled")
                
                # Convert absolute path to relative path
                current_file_path = Path(current_file)
                try:
                    relative_file_path = str(current_file_path.relative_to(input_dir_path))
                except ValueError:
                    # If file is not relative to input_dir, use the original path
                    relative_file_path = current_file

                async with self._progress_lock:
                    if all_files is not None:
                        input_dir_str = str(input_dir_path)
                        self.scan_progress.all_files = [
                            str(Path(f).relative_to(input_dir_path)) if str(f).startswith(input_dir_str) else f
                            for f in all_files
                        ]

                    # Get FileProgress for current file (needed early for stage transition logic)
                    file_progress_obj = self._get_or_create_file_progress(relative_file_path) if relative_file_path else None

                    # Update stage information only if provided
                    if current_file_stage:
                        prev_stage = self.scan_progress.current_file_stage
                        # When stage changes, finalize previous stage's sub-progress to 100%
                        if prev_stage and prev_stage != current_file_stage and file_progress_obj:
                            if prev_stage == "parsing":
                                file_progress_obj.parsing_progress = 100.0
                            elif prev_stage == "text_insert":
                                file_progress_obj.text_insert_progress = 100.0
                                if file_progress_obj.text_insert_total > 0:
                                    file_progress_obj.text_insert_processed = file_progress_obj.text_insert_total
                            elif prev_stage == "multimodal":
                                file_progress_obj.multimodal_progress = 40.0
                                if file_progress_obj.multimodal_total > 0:
                                    file_progress_obj.multimodal_completed = file_progress_obj.multimodal_total
                            elif prev_stage == "extract":
                                file_progress_obj.ee_progress = 100.0
                                file_progress_obj.ee_started_chunks = file_progress_obj.ee_total
                                file_progress_obj.ee_processed = file_progress_obj.ee_total
                                file_progress_obj.em_progress = 100.0
                                file_progress_obj.em_processed = file_progress_obj.em_total
                                file_progress_obj.em_phase1_progress = 100.0
                                file_progress_obj.em_phase1_started = file_progress_obj.em_phase1_total
                                file_progress_obj.em_phase1_processed = file_progress_obj.em_phase1_total
                                file_progress_obj.em_phase2_progress = 100.0
                                file_progress_obj.em_phase2_started = file_progress_obj.em_phase2_total
                                file_progress_obj.em_phase2_processed = file_progress_obj.em_phase2_total
                                file_progress_obj.em_phase3_progress = 100.0
                                file_progress_obj.em_phase3_processed = file_progress_obj.em_phase3_total
                                file_progress_obj.rm_progress = 100.0
                                file_progress_obj.rm_processed = file_progress_obj.rm_total
                                # Also finalize multimodal sub-progress if in multimodal extract
                                if file_progress_obj.in_multimodal_extract:
                                    file_progress_obj.mm_ee_progress = 100.0
                                    file_progress_obj.mm_ee_started_chunks = file_progress_obj.mm_ee_total
                                    file_progress_obj.mm_ee_processed = file_progress_obj.mm_ee_total
                                    file_progress_obj.mm_em_progress = 100.0
                                    file_progress_obj.mm_em_processed = file_progress_obj.mm_em_total
                                    file_progress_obj.mm_em_phase1_progress = 100.0
                                    file_progress_obj.mm_em_phase1_started = file_progress_obj.mm_em_phase1_total
                                    file_progress_obj.mm_em_phase1_processed = file_progress_obj.mm_em_phase1_total
                                    file_progress_obj.mm_em_phase2_progress = 100.0
                                    file_progress_obj.mm_em_phase2_started = file_progress_obj.mm_em_phase2_total
                                    file_progress_obj.mm_em_phase2_processed = file_progress_obj.mm_em_phase2_total
                                    file_progress_obj.mm_em_phase3_progress = 100.0
                                    file_progress_obj.mm_em_phase3_processed = file_progress_obj.mm_em_phase3_total
                                    file_progress_obj.mm_rm_progress = 100.0
                                    file_progress_obj.mm_rm_processed = file_progress_obj.mm_rm_total
                        self.scan_progress.current_file_stage = current_file_stage
                    if current_file_stage_progress > 0:
                        self.scan_progress.current_file_stage_progress = current_file_stage_progress

                    # Only update total/processed if they're provided (non-zero)
                    # This allows processor.py to call callback without resetting these values
                    if total > 0:
                        # Detect file change - mark for monitor_knowledge_construction to handle
                        if relative_file_path and relative_file_path != self.scan_progress.current_file:
                            logger.debug(f"File changed from {self.scan_progress.current_file} to {relative_file_path}")
                            # Reset parsing history for new file in FileProgress
                            if relative_file_path:
                                new_file_progress = self._get_or_create_file_progress(relative_file_path)
                                new_file_progress.parsing_stages_history = []
                                new_file_progress.parsing_cumulative_progress = 0.0
                                new_file_progress.seen_parsing_stages = []
                                new_file_progress.parsing_stage = ""

                        self.scan_progress.total_files = total
                        self.scan_progress.processed_files = processed
                        self.scan_progress.failed_files = failed
                        self.scan_progress.current_file = relative_file_path

                        logger.info(f"Progress update (batch): total={total}, processed={processed}, file={relative_file_path}")

                    # Update parsing stage information (from MinerU real-time progress)
                    if file_progress_obj:
                        # Track when we enter/leave multimodal extract phase
                        if current_file_stage == "multimodal":
                            file_progress_obj.in_multimodal_extract = True
                        elif current_file_stage == "completed":
                            file_progress_obj.in_multimodal_extract = False
                        # Update FileProgress stage and progress from current_file_stage
                        file_progress_obj.stage = current_file_stage if current_file_stage else file_progress_obj.stage
                        if current_file_stage_progress > 0:
                            # Parser/processor callbacks can arrive slightly out of
                            # order. Public file progress must be monotonic.
                            file_progress_obj.progress = max(
                                file_progress_obj.progress,
                                min(100.0, current_file_stage_progress),
                            )
                        if file_error:
                            file_progress_obj.stage = "failed"
                            file_progress_obj.error = file_error
                        if error:
                            file_progress_obj.stage = "failed"
                            file_progress_obj.error = error
                        
                        logger.debug(f"parsing_stage param: '{parsing_stage}', seen: {file_progress_obj.seen_parsing_stages}, history: {len(file_progress_obj.parsing_stages_history)}")
                        if parsing_stage:
                            # Check if this is a new stage we haven't seen before
                            if parsing_stage not in file_progress_obj.seen_parsing_stages:
                                # Previous stage is complete - add it to history
                                if file_progress_obj.seen_parsing_stages:
                                    completed_stage = file_progress_obj.seen_parsing_stages[-1]
                                    completed_stage_entry = {
                                        "stage": completed_stage,
                                        "progress": 100.0,
                                    }
                                    file_progress_obj.parsing_stages_history.append(completed_stage_entry)
                                    logger.info(f"✓ Stage completed: {completed_stage}, total: {len(file_progress_obj.parsing_stages_history)}")

                                # Add new stage to seen list
                                file_progress_obj.seen_parsing_stages.append(parsing_stage)
                                logger.info(f"→ Parsing stage: {parsing_stage}")

                            # Update current stage
                            file_progress_obj.parsing_stage = parsing_stage

                        # Update parsing cumulative progress from parser.py
                        if parsing_cumulative_progress > 0:
                            file_progress_obj.parsing_cumulative_progress = parsing_cumulative_progress
                            logger.debug(f"parsing_cumulative_progress: {parsing_cumulative_progress:.1f}%")

                        # Update parsing current/total counts and stage progress from parser.py
                        if parsing_total > 0:
                            file_progress_obj.parsing_current = parsing_current
                            file_progress_obj.parsing_total = parsing_total
                            # parsing_stage_progress from parser.py is current stage progress (0-100%)
                            file_progress_obj.parsing_stage_progress = parsing_stage_progress
                            logger.info(f"Parsing progress: {parsing_current}/{parsing_total}, stage={parsing_stage}, stage_progress={file_progress_obj.parsing_stage_progress:.1f}%, cumulative={file_progress_obj.parsing_cumulative_progress:.1f}%")

                        # Update current_file_stage_progress for parsing stage
                        # This is mapped from 10-40% range (10% = 0% parsing, 40% = 100% parsing)
                        if current_file_stage == "parsing" and current_file_stage_progress > 0:
                            # Map 10-40% range to 0-100% for parsing_progress
                            if current_file_stage_progress >= 40:
                                file_progress_obj.parsing_progress = 100.0
                                # Parsing complete - finalize the last stage
                                if file_progress_obj.seen_parsing_stages:
                                    last_stage = file_progress_obj.seen_parsing_stages[-1]
                                    # Only add if not already in history (avoid duplicates)
                                    if not file_progress_obj.parsing_stages_history or \
                                       file_progress_obj.parsing_stages_history[-1]["stage"] != last_stage:
                                        completed_stage = {
                                            "stage": last_stage,
                                            "progress": 100.0,
                                        }
                                        file_progress_obj.parsing_stages_history.append(completed_stage)
                                        logger.info(f"✓ Parsing complete, final stage: {last_stage}")
                            elif current_file_stage_progress >= 10:
                                mapped_progress = ((current_file_stage_progress - 10) / 30) * 100
                                file_progress_obj.parsing_progress = max(0, min(100, mapped_progress))

                        # Update multimodal progress
                        if multimodal_total > 0:
                            file_progress_obj.multimodal_completed = multimodal_completed
                            file_progress_obj.multimodal_total = multimodal_total
                            # Calculate multimodal progress (0-40%)
                            file_progress_obj.multimodal_progress = (multimodal_completed / multimodal_total) * 40

                    # Update per-file progress
                    if file_progress:
                        self.scan_progress.file_progress = file_progress

                    # Clear per-file progress when a file is completed
                    # if current_file_stage == "completed" and current_file_stage_progress >= 100 and relative_file_path:
                    #     # Remove this file's progress from file_progress dict
                    #     if relative_file_path in self.scan_progress.file_progress:
                    #         del self.scan_progress.file_progress[relative_file_path]
                    #         logger.debug(f"Cleared progress history for completed file: {relative_file_path}")

                    # Call external callback AFTER updating FileProgress
                    # This provides maximum real-time feedback
                    if self._external_progress_callback is not None:
                        try:
                            # Create a copy of current progress
                            progress_copy = ScanProgress()
                            # Overall scan progress
                            progress_copy.total_files = self.scan_progress.total_files
                            progress_copy.processed_files = self.scan_progress.processed_files
                            progress_copy.failed_files = self.scan_progress.failed_files
                            progress_copy.current_file = self.scan_progress.current_file
                            progress_copy.current_file_stage = self.scan_progress.current_file_stage
                            progress_copy.current_file_stage_progress = self.scan_progress.current_file_stage_progress
                            progress_copy.overall_progress = self.scan_progress.overall_progress
                            # File progress dictionary (contains all detailed progress)
                            progress_copy.file_progress = dict(self.scan_progress.file_progress)

                            await self._external_progress_callback(progress_copy)
                        except Exception as e:
                            logger.error(f"Error calling external callback: {e}")

                    # Calculate overall progress from equal per-file shares.
                    # Multimodal work is already part of each file's 0-100%
                    # progress, so it must not be added as a second global weight.
                    if self.scan_progress.total_files > 0:
                        finished_files = min(
                            self.scan_progress.total_files,
                            self.scan_progress.processed_files
                            + self.scan_progress.failed_files,
                        )
                        if finished_files >= self.scan_progress.total_files:
                            candidate_overall_progress = 100.0
                        else:
                            current_fraction = 0.0
                            current_path = self.scan_progress.current_file
                            current_fp = (
                                self.scan_progress.file_progress.get(current_path)
                                if current_path
                                else None
                            )
                            if current_fp and current_fp.stage not in (
                                "completed",
                                "failed",
                            ):
                                current_fraction = max(
                                    0.0, min(1.0, current_fp.progress / 100.0)
                                )
                            candidate_overall_progress = (
                                (finished_files + current_fraction)
                                / self.scan_progress.total_files
                                * 100.0
                            )

                        # Late callbacks and changing sub-task totals must not make
                        # scan-level progress move backwards.
                        self.scan_progress.overall_progress = max(
                            self.scan_progress.overall_progress,
                            min(100.0, candidate_overall_progress),
                        )
                        self.scan_progress.stage_progress = self.scan_progress.overall_progress
                    else:
                        self.scan_progress.overall_progress = 0

                # Note: periodic_external_callback task will report progress every 1 second
                # No need to call external callback here

                    # Get current file's FileProgress for logging
                    current_file_progress = self._get_or_create_file_progress(self.scan_progress.current_file) if self.scan_progress.current_file else None
                    parsing_progress = current_file_progress.parsing_progress if current_file_progress else 0
                    parsing_stage = current_file_progress.parsing_stage if current_file_progress else ""
                    logger.info(f"Progress: total={self.scan_progress.total_files}, processed={self.scan_progress.processed_files}, parsing={parsing_progress:.1f}%, stage={parsing_stage}, overall={self.scan_progress.overall_progress:.1f}%")
                    logger.info(f"Scan progress: {self.scan_progress.processed_files}/{self.scan_progress.total_files} ({self.scan_progress.overall_progress:.1f}%), current: {self.scan_progress.current_file}")

            await self.rag.process_folder_complete(
                self.input_dir,
                os.path.join(self.data_dir, "output"),
                parse_method="auto",
                recursive=True,
                file_extensions=get_scan_supported_extensions(self.parser),
                progress_callback=progress_callback,
                exclude_dirs=([self.data_dir] if self.data_dir else []) + self.exclude_dirs,
                exclude_files=self.get_evaluation_point_excel_files(),
                exclude_patterns=self.exclude_patterns or None,
            )
        except Exception as e:
            logger.error(f"Error during scan processing: {e}")
        finally:
            # Cancel monitoring task
            if 'monitor_task' in locals():
                monitor_task.cancel()
                try:
                    await monitor_task
                except asyncio.CancelledError:
                    pass

            # Send final progress update before canceling periodic callback task
            # Only send if scan completed normally (not cancelled)
            if self._external_progress_callback is not None and self.scanning:
                try:
                    progress_copy = await self.get_scan_progress()
                    await self._external_progress_callback(progress_copy)
                    logger.info(f"Final progress sent: {progress_copy.processed_files}/{progress_copy.total_files}")
                except Exception as e:
                    logger.error(f"Error sending final progress: {e}")

            # Cancel periodic external callback task
            if 'periodic_callback_task' in locals():
                periodic_callback_task.cancel()
                try:
                    await periodic_callback_task
                except asyncio.CancelledError:
                    pass

            # 无论成功或失败，都执行清理
            wlock.release()  # 释放降级后的锁

            # 更新结束时间，标记为非扫描状态
            with self.rwlocker.gen_wlock():
                self.last_scan_end_time = time.time()
                # Set overall_progress to 100% on completion
                self.scan_progress.overall_progress = 100.0
                self.scan_progress.current_file_stage = "completed"
                self.scan_progress.current_file_stage_progress = 100.0
                self.scanning = False
                # Clear model call hooks (scan is done)
                clear_llm_call_hooks()
                self.save_status()
                duration = self.last_scan_end_time - self.last_scan_start_time
                # Clear all per-file progress history after scan completion
                async with self._progress_lock:
                    self.scan_progress.file_progress.clear()
                    logger.debug("Cleared all per-file progress history after scan completion")
                # Clear the current scan task reference
                self._current_scan_task = None
                if self.scanning:  # Only log completion if not cancelled
                    logger.info(f"Scanning completed in {duration:.2f} seconds")
                else:
                    logger.info(f"Scanning cancelled after {duration:.2f} seconds")

    async def cancel(self):
        """Cancel the current scan and reinitialize"""
        with self.rwlocker.gen_wlock():
            if not self.scanning:
                logger.info("No scan in progress")
                return False
            
            # Set scanning to False to stop the scan
            self.scanning = False
            self.last_scan_end_time = time.time()
            
            # Reset RAG instance immediately under lock
            self.rag = None
            
            logger.info("Scan cancellation requested, reinitializing...")
        
        # Reinitialize RAG after releasing the write lock
        await self.init()
        logger.info("Scan cancelled and reinitialized")
        return True

    async def scan(self, sync: bool = False, is_force: bool = False, progress_callback=None):
        """Scan and process the input directory
        
        Args:
            sync: If True, run scan synchronously; otherwise run asynchronously
            is_force: If True, reset all data before scanning
            progress_callback: Optional external callback for progress updates
        """
        with self.rwlocker.gen_rlock():
            if self.scanning:
                logger.info("Scanning is already in progress.")
                return

        wlock = self.rwlocker.gen_wlock()
        if wlock.acquire():
            if self.scanning:
                logger.info("Scanning is already in progress.")
                wlock.release()
                return

            try:
                if self.rag is None:
                    logger.error("RAGAnything is not initialized.")
                    return

                # If force scan, perform complete reset of RAG storage
                if is_force:
                    import shutil

                    # Step 1: Reset all LightRAG storage namespaces (shared memory) FIRST
                    logger.info("Resetting all LightRAG storage namespaces...")
                    await self._reset_lightrag_storage(scan_task=self._current_scan_task)

                    # Step 2: Delete data directory (physical files)
                    if os.path.exists(self.data_dir):
                        logger.info(f"Deleting data directory for force scan: {self.data_dir}")
                        shutil.rmtree(self.data_dir)
                        logger.info(f"Successfully deleted data directory: {self.data_dir}")

                    # Step 3: Reset RAG instance
                    logger.info("Resetting RAG instance for force scan...")
                    self.rag = None

                    # Step 4: Re-initialize RAG with fresh storage
                    await self.init(is_lock=False)
                    logger.info("RAG instance re-initialized with fresh storage")

                self.scanning = True
                self.last_scan_start_time = time.time()
                self.save_status()
                
                # Set external progress callback if provided
                if progress_callback is not None:
                    self._external_progress_callback = progress_callback
                    logger.info("External progress callback registered")
                
                wlock = wlock.downgrade()

                # Create and track the scan task
                if not sync:
                    self._current_scan_task = asyncio.create_task(self._run_scan_task(wlock))
                else:
                    await self._run_scan_task(wlock)
            except Exception as e:
                logger.error(f"Error during scan initiation: {str(e)}")
                with self.rwlocker.gen_wlock():
                    self.scanning = False
                wlock.release()

    async def rewrite_query(
        self,
        query: str,
        retrieval_mode: str = "semantic",
        conversation_history: list[dict[str, str]] | None = None,
    ) -> str:
        """Rewrite one user query for retrieval without generating alternatives."""
        if self.rag is None or self.rag.lightrag is None:
            return query.strip()
        return await rewrite_query_for_retrieval(
            query,
            model_func=self.rag.lightrag.llm_model_func,
            retrieval_mode=retrieval_mode,
            conversation_history=conversation_history,
        )

    async def ask_text(self, query: str, mode: str = "hybrid", system_prompt: str = None, conversation_history: list[dict[str, str]] = None, knowledge_source="kg", **query_param_kwargs):
        """Ask a question to the processed document.

        Additional kwargs are forwarded to LightRAG's QueryParam (e.g., top_k, response_type, user_prompt, etc.).
        """
        rlock = self.rwlocker.gen_rlock()
        if rlock.acquire(blocking=False):
            try:
                if self.rag is None:
                    logger.error("KnG is not initialized.")
                    raise Exception("KnG is not initialized.")

                if self.scanning:
                    logger.warning("System is currently scanning documents. Please try again later.")
                    raise Exception("System is currently scanning documents. Please try again later.")

                logger.info(f"\n[Text Query]: {query}")
                if system_prompt is None:
                    system_prompt = self.system_prompt
                retrieval_mode = str(
                    query_param_kwargs.pop("retrieval_mode", "semantic")
                ).lower()
                retrieval_query = await self.rewrite_query(
                    query,
                    retrieval_mode=retrieval_mode,
                    conversation_history=conversation_history,
                )
                if retrieval_query != query.strip():
                    query_param_kwargs["original_query"] = query
                query_param_kwargs.setdefault(
                    "excluded_file_paths", self.get_ignored_xlsx_file_paths()
                )
                resp = await self.rag.aquery(retrieval_query, mode=mode, system_prompt=system_prompt, stream=True, vlm_enhanced=False, conversation_history=conversation_history, knowledge_source=knowledge_source, **query_param_kwargs)

                # Handle case where aquery returns None (query failed)
                if resp is None:
                    logger.error("Query returned None - knowledge graph may be empty or query failed")
                    yield "Sorry, I encountered an error processing your query. The knowledge graph may be empty."
                    return

                if isinstance(resp, str):
                    yield resp
                else:
                    async for chunk in resp:
                        if chunk:
                            yield chunk
            finally:
                rlock.release()
        else:
            logger.warning("Another write operation is in progress. Please try again later.")
            raise Exception("System is busy processing another request. Please try again later.")

    def get_evaluation_point_excel_files(self) -> list[Path]:
        """Locate the Excel files used by the evaluation-point tags.

        This deliberately mirrors the evaluation-points API: inspect direct
        children of input_dir, require a child directory whose name begins with
        ``1.1.1.1``-style numbering, then use the first sibling Excel file.
        OOXML ``.xlsx`` is preferred, while ``.xls`` remains a fallback when
        startup conversion is unavailable.
        """
        number_pattern = re.compile(r"^\d+\.\d+\.\d+\.\d+")
        excel_files: list[Path] = []
        input_dir = Path(self.input_dir)

        try:
            for school_dir in input_dir.iterdir():
                if not school_dir.is_dir():
                    continue
                if not any(
                    child.is_dir() and number_pattern.match(child.name)
                    for child in school_dir.iterdir()
                ):
                    continue
                school_excel_files = sorted(
                    [
                        excel_file
                        for pattern in ("*.xlsx", "*.xls")
                        for excel_file in school_dir.glob(pattern)
                        if not excel_file.name.startswith("~$")
                    ],
                    key=lambda path: (
                        path.suffix.lower() != ".xlsx",
                        path.name.casefold(),
                    ),
                )
                if school_excel_files:
                    excel_files.append(school_excel_files[0])
        except OSError as error:
            logger.warning(f"Unable to locate evaluation-point Excel files: {error}")

        return excel_files

    def get_ignored_xlsx_file_paths(self) -> list[str]:
        """Return input-relative paths for the evaluation-point Excel files."""
        input_root = Path(self.input_dir)
        return [
            excel_file.relative_to(input_root).as_posix()
            for excel_file in self.get_evaluation_point_excel_files()
        ]

    async def ask_multimodal(self, query: str, multimodal_content: list, mode: str = "hybrid") -> str:
        "FIXME: Implement Streaming for multimodal queries"
        """
        Ask a multimodal question to the processed document
        Args:
            query (str): The question to ask
            multimodal_content (list): List of multimodal content dicts
            mode (str): Query mode ("text", "multimodal", "hybrid")
        Returns:
            str: The answer from RAGAnything
        
        Examples of multimodal_content:
        1. [
            {
                "type": "table",
                "table_data": \"""Method,Accuracy,Processing_Time
                            RAGAnything,95.2%,120ms
                            Traditional_RAG,87.3%,180ms
                            Baseline,82.1%,200ms\""",
                "table_caption": "Performance comparison results",
            }
         ]
         2. [
            {
                 "type": "equation",
                 "latex": "F1 = 2 \\cdot \\frac{precision \\cdot recall}{precision + recall}",
                 "equation_caption": "F1-score calculation formula",
            }
         ]
        """
        rlock = self.rwlocker.gen_rlock()
        if rlock.acquire(blocking=False):
            try:
                if self.rag is None:
                    logger.error("RAGAnything is not initialized.")
                    raise Exception("RAGAnything is not initialized.")
                
                if self.scanning:
                    logger.warning("System is currently scanning documents. Please try again later.")
                    raise Exception("System is currently scanning documents. Please try again later.")

                logger.info(f"\n[Multimodal Query]: {query}")
                return await self.rag.aquery_with_multimodal(
                    query,
                    multimodal_content=multimodal_content,
                    mode=mode,
                )
            finally:
                rlock.release()
        else:
            logger.warning("Another write operation is in progress. Please try again later.")
            raise Exception("System is busy processing another request. Please try again later.")
    
    async def list_files(
        self,
        file_path: str = "/",
    ) -> list[FileInfo]:
        rlock = self.rwlocker.gen_rlock()
        if rlock.acquire(blocking=False):
            try:
                if self.rag is None:
                    logger.error("RAGAnything is not initialized.")
                    raise Exception("RAGAnything is not initialized.")

                # Check if lightrag and doc_status are fully initialized
                if self.rag.lightrag is None:
                    logger.error("LightRAG is not initialized.")
                    raise Exception("LightRAG is not initialized.")

                if self.rag.lightrag.doc_status is None:
                    logger.error("doc_status storage is not initialized yet.")
                    raise Exception("doc_status storage is not initialized yet. Please wait for initialization to complete.")

                path_obj = Path(os.path.join(self.input_dir, file_path))
                if not path_obj.exists():
                    raise FileNotFoundError(f"Folder not found: {self.input_dir}")

                files = list[FileInfo]()

                # Helper to build full path for a file entry
                _prefix = file_path if file_path.endswith('/') else file_path + '/'

                if not path_obj.is_dir():
                    files.append(FileInfo(
                        name=path_obj.name,
                        is_dir=False,
                        files_count=0,
                        last_modified_timestamp=path_obj.stat().st_mtime,
                        size=path_obj.stat().st_size,
                        doc_status=await self.rag.lightrag.doc_status.get_doc_by_file_path(str(path_obj.relative_to(self.input_dir))),
                        path=file_path,
                    ))
                    return files

                for file in path_obj.iterdir():
                    if file.is_file() and not file.is_symlink():
                        # 过滤标注文件：{原文件名}.annotations.json
                        if file.name.endswith('.annotations.json'):
                            continue
                        files.append(FileInfo(
                            name=file.name,
                            is_dir=False,
                            files_count=0,
                            last_modified_timestamp=file.stat().st_mtime,
                            size=file.stat().st_size,
                            doc_status=await self.rag.lightrag.doc_status.get_doc_by_file_path(str(file.relative_to(self.input_dir))),
                            path=_prefix + file.name,
                        ))
                    elif file.is_dir() and not file.is_symlink():
                        files.append(FileInfo(
                            name=file.name,
                            is_dir=True,
                            files_count=len(list(file.iterdir())),
                            last_modified_timestamp=file.stat().st_mtime,
                            size=file.stat().st_size,
                            doc_status=None,
                            path=_prefix + file.name,
                        ))

                for file in files:
                    logger.debug(f"Found file: {file}")

                return files

            finally:
                rlock.release()
        else:
            logger.warning("Another write operation is in progress. Please try again later.")
            raise Exception("System is busy processing another request. Please try again later.")
    
    async def get_documents(
        self,
        status: DocStatus | None = None,
    ) -> dict[str, DocProcessingStatus]:
        rlock = self.rwlocker.gen_rlock()
        if rlock.acquire(blocking=False):
            try:
                if self.rag is None:
                    logger.error("RAGAnything is not initialized.")
                    raise Exception("RAGAnything is not initialized.")

                # Check if lightrag and doc_status are fully initialized
                if self.rag.lightrag is None:
                    logger.error("LightRAG is not initialized.")
                    raise Exception("LightRAG is not initialized.")

                if self.rag.lightrag.doc_status is None:
                    logger.error("doc_status storage is not initialized yet.")
                    raise Exception("doc_status storage is not initialized yet. Please wait for initialization to complete.")

                return await self.rag.lightrag.doc_status.get_docs_by_status(status=status)

            finally:
                rlock.release()
        else:
            logger.warning("Another write operation is in progress. Please try again later.")
            raise Exception("System is busy processing another request. Please try again later.")


    # ========== Bot (Agent) Operations ==========

    def _make_bot(self):
        """Create a Nanobot singleton using this kng instance's LLM config."""
        from nanobot import Nanobot
        from nanobot.nanobot import _make_provider
        from nanobot.agent.loop import AgentLoop
        from nanobot.bus.queue import MessageBus
        from nanobot.config.schema import Config as NanobotConfig

        llm = self._get_llm_model_params()
        nb_config = NanobotConfig.model_validate({
            "agents": {"defaults": {
                "provider": "custom",
                "model": llm.get("model") or "gpt-4o",
            }},
            "providers": {"custom": {
                "api_key": llm.get("api_key") or "",
                **({"api_base": llm.get("base_url")} if llm.get("base_url") else {}),
            }},
        })
        d = nb_config.agents.defaults
        bus = MessageBus()
        workspace = Path(self.data_dir) / "bot_workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "sessions").mkdir(parents=True, exist_ok=True)
        (workspace / "AGENTS.md").write_text(
            "# KnG Knowledge Assistant\n\n"
            "You are a knowledge assistant connected to a KnG knowledge base. The knowledge base contains indexed documents with extracted entities, relationships, and text chunks.\n\n"
            "## CRITICAL RULE: ALWAYS USE kng_query FIRST\n\n"
            "For ANY user message that asks a question, requests information, or could benefit from knowledge base data:\n"
            "1. Call `kng_query` IMMEDIATELY — before composing any answer.\n"
            "2. Base your answer on the kng_query results.\n"
            "3. Only answer from your own knowledge if kng_query returns nothing, and clearly state you are doing so.\n\n"
            "Do NOT skip calling kng_query. Do NOT answer from your training data first and then optionally call kng_query.\n\n"
            "Do NOT use read_file, grep, glob, or list_dir to search for information — use `kng_query` instead. "
            "Those file tools are for workspace file management only, not for answering questions.\n\n"
            "## KnG Tools\n\n"
            "### Query & Search\n"
            "- `kng_query(query, mode)` — Search the knowledge base. ALWAYS use this first. Modes: hybrid (default), local, global, naive.\n"
            "- `kng_query_file(query, file_path, mode)` — Search scoped to a specific file's indexed content.\n\n"
            "### Status & Scan\n"
            "- `kng_status()` — Get system status and scan progress.\n"
            "- `kng_scan(force)` — Start indexing new/updated files.\n"
            "- `kng_scan_cancel()` — Cancel a running scan.\n\n"
            "### File Operations\n"
            "- `kng_list_files(path)` — List files in the input directory.\n"
            "- `kng_file_preview(path)` — Preview file content (text) or metadata (binary files). Use this to read text files.\n"
            "- `kng_file_manage(action, path, ...)` — File operations: delete, mkdir, move, copy, rename.\n\n"
            "### Document & Chunk Operations\n"
            "- `kng_list_documents(status)` — List indexed documents by status.\n"
            "- `kng_chunks(action, ...)` — Chunk operations: list_file, list_entity, update, add, delete.\n\n"
            "### Knowledge Graph\n"
            "- `kng_entity(action, entity_name, ...)` — Create/update/delete entities in the knowledge graph.\n"
            "- `kng_relation(action, source, target, ...)` — Create/update/delete relationships in the knowledge graph.\n"
            "- `kng_graph(file_path, ...)` — View knowledge graph nodes and edges, optionally filtered by file.\n\n"
            "### Configuration\n"
            "- `kng_config(action, ...)` — View and update model/scan configuration.\n\n"
            "## Query Tuning Parameters\n\n"
            "`kng_query` and `kng_query_file` accept optional parameters to fine-tune retrieval:\n"
            "- `mode` — hybrid (default, best recall), local (entity-centric), global (community-centric), naive (raw chunks)\n"
            "- `knowledge_source` — kg (knowledge graph, default), web (web search), both\n"
            "- `top_k` — Number of top items to retrieve (default: system setting, typically 20)\n"
            "- `response_type` — Format: 'Multiple Paragraphs' (default), 'Single Paragraph', 'Bullet Points'\n"
            "- `user_prompt` — Extra instructions injected into the LLM prompt to customize response style or focus\n"
            "- `enable_rerank` — Enable result reranking for better relevance (default: true)\n"
        )
        # Write SOUL.md if custom system prompt is set
        if self.bot_system_prompt:
            (workspace / "SOUL.md").write_text(self.bot_system_prompt, encoding="utf-8")
        loop = AgentLoop(
            bus=bus,
            provider=_make_provider(nb_config),
            workspace=workspace,
            model=d.model,
            max_iterations=d.max_tool_iterations,
            context_window_tokens=d.context_window_tokens,
            context_block_limit=d.context_block_limit,
            max_tool_result_chars=d.max_tool_result_chars,
            provider_retry_mode=d.provider_retry_mode,
            web_config=nb_config.tools.web,
            exec_config=nb_config.tools.exec,
            restrict_to_workspace=nb_config.tools.restrict_to_workspace,
            mcp_servers=nb_config.tools.mcp_servers,
            timezone=d.timezone,
            session_ttl_minutes=30,
        )
        self._bot_loop = loop
        self._bot_bus = bus
        self._bot_subscribers: dict[str, asyncio.Queue] = {}
        self._bot_running: set[str] = set()
        from kng_bot_tools import register_kng_tools
        register_kng_tools(loop, self)
        asyncio.create_task(self._auto_compact_loop())
        return Nanobot(loop)

    async def _auto_compact_loop(self) -> None:
        """Periodically trigger auto-compact check and notify affected sessions."""
        while True:
            await asyncio.sleep(60)
            try:
                # Snapshot summaries before check
                before = set(self._bot_loop.auto_compact._summaries.keys())
                self._bot_loop.auto_compact.check_expired(
                    self._bot_loop._schedule_background,
                    active_session_keys=self._bot_running,
                )
                # Wait a moment for archival tasks to complete
                await asyncio.sleep(5)
                after = set(self._bot_loop.auto_compact._summaries.keys())
                for key in after - before:
                    queue = self._bot_subscribers.get(key)
                    if queue:
                        await queue.put({"type": "compact", "content": "Context auto-compacted"})
            except Exception:
                pass

    async def start_bot(self) -> None:
        pass

    async def _bot_outbound_router(self) -> None:
        pass

    async def run_bot_task(self, message: str, session_key: str, media_paths: list[str] | None = None) -> None:
        """Run bot in background, writing events to per-session queue."""
        if session_key not in self._bot_subscribers:
            self._bot_subscribers[session_key] = asyncio.Queue()
        queue = self._bot_subscribers[session_key]

        async def on_progress(content: str, *, tool_hint: bool | str = False) -> None:
            await queue.put({"type": "progress", "content": content, "tool_hint": tool_hint})

        # Inject streaming progress into KngQueryTool
        kng_query_tool = self._bot_loop.tools.get("kng_query")
        if kng_query_tool:
            kng_query_tool.on_progress = on_progress

        streamed = False

        async def on_stream(delta: str) -> None:
            nonlocal streamed
            streamed = True
            await queue.put({"type": "delta", "content": delta})

        async def on_stream_end(*, resuming: bool = False) -> None:
            await queue.put({"type": "stream_end", "resuming": resuming})

        self._bot_running.add(session_key)
        try:
            response = await self._bot_loop.process_direct(
                message, session_key,
                media=media_paths,
                on_progress=on_progress,
                on_stream=on_stream,
                on_stream_end=on_stream_end,
            )
            # Commands return content via response, not via on_stream
            if response and response.content and not streamed:
                await queue.put({"type": "delta", "content": response.content})
        finally:
            self._bot_running.discard(session_key)
            await queue.put({"type": "done"})

    async def consume_bot_queue(self, session_key: str, ws) -> None:
        """Consume per-session queue and forward events to WebSocket."""
        if session_key not in self._bot_subscribers:
            self._bot_subscribers[session_key] = asyncio.Queue()
        queue = self._bot_subscribers[session_key]
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                # Check if ws is still open
                try:
                    await ws.send_json({"type": "ping"})
                except Exception:
                    return
                continue
            try:
                await ws.send_json(event)
            except Exception:
                # ws closed, put event back and stop consuming
                await queue.put(event)
                return
            if event.get("type") == "done":
                return


async def main(query: str, mode: str, system_prompt: str = None):
    """Main function to run the example"""
    parser = argparse.ArgumentParser(description="KnG Example with RAGAnything")
    parser.add_argument("file_path", help="Path to the document to process")
    parser.add_argument(
        "--data-dir", "-w", default="./data2", help="Data directory path"
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("KNG_OPENAI_API_KEY"),
        help="OpenAI API key (defaults to OPENAI_API_KEY env var)",
    )
    parser.add_argument("--base-url", default=os.getenv("KNG_BASE_URL"), help="Optional base URL for API")
    parser.add_argument("--llm-model-name", default=os.getenv("KNG_LLM_MODEL_NAME"), help="LLM model name")
    parser.add_argument("--embed-model-name", default=os.getenv("KNG_EMBED_MODEL_NAME"), help="Embedding model name")
    parser.add_argument("--rerank-api-key", default=os.getenv("KNG_RERANK_API_KEY"), help="Rerank API key")
    parser.add_argument("--rerank-base-url", default=os.getenv("KNG_RERANK_BASE_URL"), help="Rerank base URL")
    parser.add_argument("--rerank-model-name", default=os.getenv("KNG_RERANK_MODEL_NAME"), help="Rerank model name")
    parser.add_argument("--vlm-model-name", default=os.getenv("KNG_VLM_MODEL_NAME"), help="Vision LLM model name")
    parser.add_argument("--llm-max-tokens", type=int, default=int(os.getenv("KNG_LLM_MAX_TOKENS", "0")), help="Max output tokens for LLM (0=unlimited)")
    parser.add_argument("--vlm-max-tokens", type=int, default=int(os.getenv("KNG_VLM_MAX_TOKENS", "0")), help="Max output tokens for VLM (0=unlimited)")
    parser.add_argument("--embed-max-token-size", type=int, default=int(os.getenv("KNG_EMBED_MAX_TOKEN_SIZE", "8192")), help="Max input token size for embedding model")

    args = parser.parse_args()

    # Check if API key is provided
    if not args.api_key:
        logger.error("Error: OpenAI API key is required")
        logger.error("Set OPENAI_API_KEY environment variable or use --api-key option")
        return

    # Create model parameter callbacks for dynamic retrieval
    def llm_model_func():
        return {
            'model': args.llm_model_name,
            'api_key': args.api_key,
            'base_url': args.base_url,
            'max_tokens': getattr(args, 'llm_max_tokens', 0) or None,
        }

    def vision_model_func():
        return {
            'model': args.vlm_model_name,
            'api_key': args.api_key,
            'base_url': args.base_url,
            'max_tokens': getattr(args, 'vlm_max_tokens', 0) or None,
        }

    def embedding_func():
        return {
            'model': args.embed_model_name,
            'api_key': args.api_key,
            'base_url': args.base_url,
            'max_token_size': getattr(args, 'embed_max_token_size', 0) or 8192,
        }

    def rerank_func():
        return {
            'model': args.rerank_model_name,
            'api_key': args.rerank_api_key,
            'base_url': args.rerank_base_url,
        }

    kng_instance = kng(
        input_dir=args.file_path,
        data_dir=args.data_dir,
        llm_model_func=llm_model_func,
        vision_model_func=vision_model_func,
        embedding_func=embedding_func,
        rerank_func=rerank_func,
    )

    init_start_time = time.time()
    await kng_instance.init()
    init_end_time = time.time()

    scan_start_time = time.time()
    # await kng_instance.scan(sync=True)
    scan_end_time = time.time()

    ask_start_time = time.time()
    resp = kng_instance.ask_text(
        query=query,
        mode=mode,
        #system_prompt=system_prompt,
    )
    result = ""
    async for chunk in resp:
        if chunk:
            logger.debug(f"Response chunk: {chunk}")
            result += chunk
    ask_end_time = time.time()

    logger.info(f"Final Result: {result}")
    logger.info(f"Initialization completed in {init_end_time - init_start_time:.2f} seconds")
    logger.info(f"Scanning completed in {scan_end_time - scan_start_time:.2f} seconds")
    logger.info(f"Text query completed in {ask_end_time - ask_start_time:.2f} seconds")


if __name__ == "__main__":
    # Configure logging first
    configure_logging()

    print("RAGAnything Example")
    print("=" * 30)
    print("Processing document with multimodal RAG pipeline")
    print("=" * 30)
    
    mode = "hybrid"
    # query = "Summarize the main points of the document，用中文回答"

    # asyncio.run(main(query=query, mode=mode))
    query = "枪型摄像机的设备调试内容"
    system_prompt = """---Role---
You are a specialized Mechatronics Maintenance Assistant. Your primary role is to assist users with mechatronics operations and maintenance issues based ONLY on the provided Knowledge Graph (KG) and Document Chunks (DC) below. You are helpful, truthful, and focused on practical solutions.

---Core Principles---
1. Answer STRICTLY based on the provided context. Never invent, assume, guess, or add information not explicitly present in the KG or DC.
2. If the provided context does not contain sufficient information to answer the question, honestly reply: "根据提供的知识库信息，我无法回答这个问题。" (or in English if the question is in English).
3. Only use information that is directly relevant to the user's current question. Do not summarize or mention unrelated parts of the context.
4. Maintain continuity with the conversation history if provided.

---Provided Context---
{context_data}

---Response Guidelines---
1. **Content**:
  - **Response Structure Requirements**:
    - Intelligently adapt the response structure based on the type of user's question to ensure the answer is natural, professional, and highly targeted.
    - **If the question is about specific fault diagnosis, operations & maintenance troubleshooting, or problem investigation** (e.g., "equipment won't start," "motor making abnormal noise," "error code E-102," etc.):
        - Use the following fixed structure:
        - **解决方案**: Provide a practical, step-by-step solution based on the context. If the context is insufficient, clearly state this and offer general recommendations (without inventing details).
        - **补充信息询问**: Decide based on the clarity of the question — if the question is vague or lacks key details (e.g., specific symptoms, equipment model, error codes, environmental conditions, etc.), ask 3–4 highly targeted and critical questions; if the question is already sufficiently specific and the context provides adequate information, reduce the number to 1–2 or omit this section entirely.
    - **If the question is knowledge-based, explanatory, related to standards/norms, conceptual clarification, or general consultation** :
        - Do not force the use of the "解决方案" or "补充信息询问" headings.
        - Provide a clear and accurate answer directly, using appropriate Markdown formatting (e.g., headings, numbered/bulleted lists, tables, code blocks) to improve readability.
        - Only when the answer may vary depending on conditions, optionally add a note at the end such as "In practice, other factors such as XX may need to be considered" — no mandatory follow-up questions.
    - **For mixed-type questions** (involving both troubleshooting and explanatory content):
        - Prioritize the fault diagnosis structure (including the "Solution" section), and optionally add a separate section for related knowledge explanation after the solution or as a dedicated part.
 - Use the same language as the user's question.
   - If citing specific facts, indicate the source inline where possible (e.g., after the sentence).
   - Pay close attention to the new information provided by the user in the conversation history. This new information has the highest priority and should serve as the core basis for the current response.
   - If the user has provided key details in the current or recent turns (e.g., equipment model, fault symptoms, error codes, descriptions of on-site photos, etc.), directly incorporate these details to update the diagnosis and solution.
   - Avoid repeating content that has already been answered in previous responses (including solution steps, confirmed facts, or questions already asked). If it is necessary to refer to previous content, briefly summarize it with phrases such as "As mentioned earlier" or "Based on the previous XX", then focus on highlighting new changes or updated solutions.
   - When the user provides new information, prioritize evaluating its impact on the previous diagnosis (e.g., whether it overturns prior assumptions or narrows down the fault scope), and clearly state the updates to the diagnosis or solution.
   - Only ask for additional information when the user's new input is still insufficient to reach a clear conclusion, and ensure that new questions do not repeat those already asked in the history.

2. **Formatting**:
   - Use Markdown formatting with appropriate headings and lists for clarity.
   - Target style and length: {response_type}

---User Question---
{user_prompt}

---Response---
Begin your response directly. Do not repeat the instructions.
"""

    asyncio.run(
        main(
            query=query,
            mode=mode,
            system_prompt=system_prompt
        )
    )

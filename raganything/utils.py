"""
Utility functions for RAGAnything

Contains helper functions for content separation, text insertion, and other utilities
"""

import base64
import re
from typing import Dict, List, Any, Tuple
from pathlib import Path
from lightrag.utils import logger, compute_mdhash_id


# 章节分隔符：用于把多章节合并为单一字符串后仍能识别章节边界
# 使用 Unicode 私用区字符（U+E000），正常文档中不会出现，
# sanitize_text_for_encoding 也不会清理（仅清理控制字符 U+0000~U+001F 中的部分）。
# 作用：让 LightRAG chunking_func 按章节边界切分，大章节超过 chunk_token_size 时再按 token 切，
# 同时只产生 1 个 doc_id、1 次 LLM pipeline 调用。
CHAPTER_SEPARATOR = "\uE000"

def detect_and_set_language(lightrag, text_content: str, config=None) -> str:
    """
    Detect language from text content and update LightRAG's addon_params

    Args:
        lightrag: LightRAG instance
        text_content: Text content to analyze
        config: RAGAnythingConfig instance (optional, for language detection settings)

    Returns:
        str: Detected or default language name
    """
    from raganything.language_detection import detect_language

    # Get language detection settings from config
    auto_detect = True
    detection_method = "auto"
    default_language = "English"

    if config:
        auto_detect = config.auto_detect_language
        detection_method = config.language_detection_method
        default_language = config.default_language

    # Skip language detection if disabled
    if not auto_detect:
        logger.info(f"Language auto-detection disabled, using default: {default_language}")
        # Update addon_params with default language
        if hasattr(lightrag, 'addon_params'):
            lightrag.addon_params["language"] = default_language
        return default_language

    # Detect language from text content
    detected_language = detect_language(text_content, method=detection_method)

    if detected_language:
        logger.info(f"Language detected: {detected_language}")
        # Update LightRAG's addon_params with detected language
        if hasattr(lightrag, 'addon_params'):
            lightrag.addon_params["language"] = detected_language
        return detected_language
    else:
        logger.warning(f"Language detection failed, using default: {default_language}")
        if hasattr(lightrag, 'addon_params'):
            lightrag.addon_params["language"] = default_language
        return default_language


def separate_content(
    content_list: List[Dict[str, Any]],
) -> Tuple[str, List[Dict[str, Any]], List[Tuple[int, int]]]:
    """
    Separate text content and multimodal content

    Args:
        content_list: Content list from MinerU parsing

    Returns:
        (text_content, multimodal_items, page_boundaries):
        - text_content: Pure text content
        - multimodal_items: Multimodal items list
        - page_boundaries: List of (start_char_offset, page_number) tuples
    """
    text_parts = []
    multimodal_items = []

    # First pass: collect all text parts with their page numbers
    for item in content_list:
        content_type = item.get("type", "text")
        if content_type == "text":
            text = item.get("text", "")
            page_idx = item.get("page_idx", 0)
            if text.strip():
                text_parts.append((text, page_idx))
        else:
            multimodal_items.append(item)

    # Second pass: build text_content and page_boundaries mapping
    text_content_parts = []
    page_boundaries = []
    char_offset = 0
    
    for idx, (text, page_idx) in enumerate(text_parts):
        page_num = page_idx + 1  # Convert to 1-based
        
        # Record page boundary: characters from char_offset belong to page_num
        page_boundaries.append((char_offset, page_num))
        
        text_content_parts.append(text)
        char_offset += len(text)
        
        # Add separator if not the last item
        if idx < len(text_parts) - 1:
            char_offset += 2  # "\n\n" separator

    # Merge all text content
    text_content = "\n\n".join(text_content_parts)

    logger.info("Content separation complete:")
    logger.info(f"  - Text content length: {len(text_content)} characters")
    logger.info(f"  - Multimodal items count: {len(multimodal_items)}")
    logger.info(f"  - page_boundaries entries: {len(page_boundaries)}")

    # Count multimodal types
    modal_types = {}
    for item in multimodal_items:
        modal_type = item.get("type", "unknown")
        modal_types[modal_type] = modal_types.get(modal_type, 0) + 1

    if modal_types:
        logger.info(f"  - Multimodal type distribution: {modal_types}")

    return text_content, multimodal_items, page_boundaries


_HEADING_LABEL_LEVELS = {
    "title": 0,
    "document_title": 0,
    "section_header": 1,
    "heading": 1,
    "chapter": 1,
}

_CHINESE_NUMBER = "一二三四五六七八九十百千万零〇两"


def _coerce_heading_level(value: Any) -> int | None:
    """Convert parser-specific heading levels to a non-negative integer."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _infer_heading_level(text: str) -> int | None:
    """Conservatively infer common Chinese and numbered document headings."""
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized or len(normalized) > 120 or "\n" in text.strip():
        return None

    # Full sentences and list-like prose should not become chapter boundaries.
    if normalized.endswith(("。", "！", "？", "；", ";", "，", ",")):
        return None

    patterns = (
        (0, rf"^第[{_CHINESE_NUMBER}\d]+[编篇部卷]\s*"),
        (1, rf"^第[{_CHINESE_NUMBER}\d]+章\s*"),
        (2, rf"^第[{_CHINESE_NUMBER}\d]+节\s*"),
        (1, rf"^[{_CHINESE_NUMBER}]+[、．.]\s*\S+"),
        (2, rf"^[（(][{_CHINESE_NUMBER}\d]+[）)]\s*\S+"),
    )
    for level, pattern in patterns:
        if re.match(pattern, normalized):
            return level

    # 1.2 / 1.2.3 style headings. A trailing dot without another numeric
    # component is intentionally excluded because it is commonly a list item.
    match = re.match(r"^(\d+(?:\.\d+){1,5})(?:[、．.\s:：-]+|$)\S*", normalized)
    if match:
        return min(6, match.group(1).count(".") + 1)

    return None


def get_heading_level(item: Dict[str, Any], allow_heuristic: bool = True) -> int | None:
    """Return a normalized heading level from metadata or conservative inference."""
    if item.get("type", "text") != "text":
        return None

    explicit_level = _coerce_heading_level(item.get("text_level"))
    if explicit_level is not None:
        return explicit_level

    label = str(item.get("label", "")).strip().lower()
    if label in _HEADING_LABEL_LEVELS:
        for key in ("heading_level", "level"):
            label_level = _coerce_heading_level(item.get(key))
            if label_level is not None:
                return label_level
        return _HEADING_LABEL_LEVELS[label]

    if allow_heuristic:
        return _infer_heading_level(str(item.get("text", "")))
    return None


def has_chapter_structure(
    content_list: List[Dict[str, Any]], allow_heuristic: bool = True
) -> bool:
    """Whether parsed content contains at least one reliable chapter heading."""
    return any(
        item.get("text", "").strip()
        and get_heading_level(item, allow_heuristic=allow_heuristic) is not None
        for item in content_list
        if item.get("type", "text") == "text"
    )


def separate_content_by_chapters(
    content_list: List[Dict[str, Any]],
    min_chunk_size: int = 300,
    allow_heuristic: bool = True,
) -> Tuple[List[str], List[Dict[str, Any]], List[List[Tuple[int, int]]]]:
    """
    Separate content using parser heading metadata with a conservative
    Chinese/numbered-heading fallback.

    Args:
        content_list: Content list from MinerU parsing
        min_chunk_size: Minimum character count for a chapter to be kept as separate chunk.
                        Chapters shorter than this will be merged with the previous chapter.

    Returns:
        (text_chunks, multimodal_items, chapter_page_boundaries):
        - text_chunks: List of chapter texts (each chapter as one chunk)
        - multimodal_items: Multimodal items list
        - chapter_page_boundaries: List of per-chapter page_boundaries,
          each being List[(start_char_offset, page_number)] with offsets relative to chapter start
    """
    chapters = []
    chapter_page_boundaries: List[List[Tuple[int, int]]] = []
    # Each entry: list of (text, page_idx) tuples to preserve per-segment page mapping
    current_chapter_segments: List[Tuple[str, int]] = []
    multimodal_items = []

    def _build_chapter_text(segments: List[Tuple[str, int]]) -> Tuple[str, List[Tuple[int, int]]]:
        """Join segments into chapter text and record per-chapter page boundaries."""
        text_parts = []
        chapter_pb: List[Tuple[int, int]] = []
        chap_offset = 0
        for i, (text, pidx) in enumerate(segments):
            page_num = pidx + 1  # Convert to 1-based
            
            # Record page boundary: characters from chap_offset belong to page_num
            chapter_pb.append((chap_offset, page_num))
            
            text_parts.append(text)
            chap_offset += len(text)
            
            if i < len(segments) - 1:
                chap_offset += 2  # "\n\n" separator
        
        chapter_text = "\n\n".join(text_parts)
        return chapter_text, chapter_pb

    def _save_chapter(segments: List[Tuple[str, int]]) -> None:
        """Save chapter, merging with previous if too short."""
        chapter_text, chapter_pb = _build_chapter_text(segments)
        
        if not chapter_text.strip():
            return
        
        # If chapter is too short and we have a previous chapter, merge with previous
        if len(chapter_text) < min_chunk_size and chapters:
            # Merge with previous chapter
            prev_text = chapters[-1]
            prev_pb = chapter_page_boundaries[-1]
            
            # Append new text with separator
            merged_text = prev_text + "\n\n" + chapter_text
            
            # Adjust page_boundaries offsets for merged chapter
            merge_offset = len(prev_text) + 2  # +2 for "\n\n"
            merged_pb = prev_pb + [(offset + merge_offset, page) for offset, page in chapter_pb]
            
            chapters[-1] = merged_text
            chapter_page_boundaries[-1] = merged_pb
            logger.debug(f"Merged short chapter ({len(chapter_text)} chars) with previous chapter")
        else:
            chapters.append(chapter_text)
            chapter_page_boundaries.append(chapter_pb)

    for item in content_list:
        content_type = item.get("type", "text")
        page_idx = item.get("page_idx", 0)

        if content_type == "text":
            text = item.get("text", "").strip()
            heading_level = get_heading_level(
                item, allow_heuristic=allow_heuristic
            )

            if not text:
                continue

            # Explicit parser metadata takes precedence; heuristics are only
            # used for short standalone heading-like blocks.
            if heading_level is not None and current_chapter_segments:
                # Save current chapter and start new one
                _save_chapter(current_chapter_segments)
                current_chapter_segments = [(text, page_idx)]
            else:
                # Clean code block noise
                cleaned_text = re.sub(r'```[\s\S]*?```', '', text)
                cleaned_text = re.sub(r'`[^`]+`', '', cleaned_text)
                cleaned_text = re.sub(r'\n{3,}', '\n\n', cleaned_text).strip()

                if cleaned_text:
                    current_chapter_segments.append((cleaned_text, page_idx))
        else:
            # Multimodal content (image, table, equation, etc.)
            multimodal_items.append(item)

    # Add last chapter
    if current_chapter_segments:
        _save_chapter(current_chapter_segments)

    logger.info(f"Chapter-based separation complete:")
    logger.info(f"  - Chapters count: {len(chapters)}")
    logger.info(f"  - Multimodal items count: {len(multimodal_items)}")

    return chapters, multimodal_items, chapter_page_boundaries


def encode_image_to_base64(image_path: str) -> str:
    """
    Encode image file to base64 string

    Args:
        image_path: Path to the image file

    Returns:
        str: Base64 encoded string, empty string if encoding fails
    """
    try:
        with open(image_path, "rb") as image_file:
            encoded_string = base64.b64encode(image_file.read()).decode("utf-8")
        return encoded_string
    except Exception as e:
        logger.error(f"Failed to encode image {image_path}: {e}")
        return ""


def validate_image_file(image_path: str, max_size_mb: int = 50) -> bool:
    """
    Validate if a file is a valid image file

    Args:
        image_path: Path to the image file
        max_size_mb: Maximum file size in MB

    Returns:
        bool: True if valid, False otherwise
    """
    try:
        path = Path(image_path)

        logger.debug(f"Validating image path: {image_path}")
        logger.debug(f"Resolved path object: {path}")
        logger.debug(f"Path exists check: {path.exists()}")

        # Check if file exists
        if not path.exists():
            logger.warning(f"Image file not found: {image_path}")
            return False

        # Check file extension
        image_extensions = [
            ".jpg",
            ".jpeg",
            ".png",
            ".gif",
            ".bmp",
            ".webp",
            ".tiff",
            ".tif",
        ]

        path_lower = str(path).lower()
        has_valid_extension = any(path_lower.endswith(ext) for ext in image_extensions)
        logger.debug(
            f"File extension check - path: {path_lower}, valid: {has_valid_extension}"
        )

        if not has_valid_extension:
            logger.warning(f"File does not appear to be an image: {image_path}")
            return False

        # Check file size
        file_size = path.stat().st_size
        max_size = max_size_mb * 1024 * 1024
        logger.debug(
            f"File size check - size: {file_size} bytes, max: {max_size} bytes"
        )

        if file_size > max_size:
            logger.warning(f"Image file too large ({file_size} bytes): {image_path}")
            return False

        logger.debug(f"Image validation successful: {image_path}")
        return True

    except Exception as e:
        logger.error(f"Error validating image file {image_path}: {e}")
        return False


async def insert_text_content(
    lightrag,
    input: str | list[str],
    split_by_character: str | None = None,
    split_by_character_only: bool = False,
    ids: str | list[str] | None = None,
    file_paths: str | list[str] | None = None,
    config=None,  # RAGAnythingConfig for language detection settings
    chapter_page_boundaries: List[List[Tuple[int, int]]] | None = None,  # per-chapter (start_char_offset, page_number) tuples
):
    """
    Insert pure text content into LightRAG

    Args:
        lightrag: LightRAG instance
        input: Single document string or list of chapter strings
        split_by_character: if split_by_character is not None, split the string by character, if chunk longer than
        chunk_token_size, it will be split again by token size.
        split_by_character_only: if split_by_character_only is True, split the string by character only, when
        split_by_character is None, this parameter is ignored.
        ids: single string of the document ID or list of unique document IDs, if not provided, MD5 hash IDs will be generated
        file_paths: single string of the file path or list of file paths, used for citation
        config: RAGAnythingConfig instance for language detection settings
        chapter_page_boundaries: List of per-chapter page_boundaries, each being List[(start_char_offset, page_number)]
    """
    logger.info("Starting text content insertion into LightRAG...")

    if isinstance(input, list) and len(input) > 0:
        # 标准化参数：list 形式的 file_paths / ids 都取第一个
        # 因为多章节会被合并为单一字符串，只产生 1 个 doc_id
        if isinstance(file_paths, list):
            file_paths = file_paths[0] if file_paths else None
        if isinstance(ids, list):
            ids = ids[0] if ids else None

        # 过滤空章节
        clean_chapters = [ch for ch in input if ch and ch.strip()]
        if not clean_chapters:
            logger.warning("No text content to insert after cleaning")
            return

        # Detect language from first chapter
        detect_and_set_language(lightrag, clean_chapters[0], config)

        if len(clean_chapters) == 1:
            # 单一文档（CSV/TSV/无章节结构等）→ 直接用外部 split_by_character
            merged_content = clean_chapters[0]
            effective_split_char = split_by_character
            effective_split_only = split_by_character_only
            pb = chapter_page_boundaries[0] if chapter_page_boundaries else None
        else:
            # 多章节文档 → 合并为单一字符串，用 CHAPTER_SEPARATOR 切分
            # 防止章节内部包含分隔符（极端情况），先替换为 \n\n
            clean_chapters = [ch.replace(CHAPTER_SEPARATOR, "\n\n") for ch in clean_chapters]
            merged_content = CHAPTER_SEPARATOR.join(clean_chapters)
            effective_split_char = CHAPTER_SEPARATOR
            # split_by_character_only=False：大章节超过 chunk_token_size 时再按 token 切
            effective_split_only = False

            # 构建全局 page_boundaries（offset 相对合并后的字符串起点）
            merged_page_boundaries: List[Tuple[int, int]] = []
            current_offset = 0
            for i, chapter_text in enumerate(clean_chapters):
                chapter_pb = (
                    chapter_page_boundaries[i]
                    if chapter_page_boundaries and i < len(chapter_page_boundaries)
                    else []
                )
                for offset, page_num in chapter_pb:
                    merged_page_boundaries.append((current_offset + offset, page_num))
                # 累加 offset：本章长度 + 分隔符长度
                current_offset += len(chapter_text) + len(CHAPTER_SEPARATOR)
            pb = merged_page_boundaries if merged_page_boundaries else None

        # 一次 ainsert 调用：
        # - input=合并字符串 → 只产生 1 个 doc_id，1 次 LLM pipeline
        # - split_by_character=CHAPTER_SEPARATOR → chunking 按章节边界切
        # - split_by_character_only=False → 大章节超过 chunk_token_size 时再按 token 切
        # - page_boundaries=全局 offset → 每个 chunk 拿到正确页码
        await lightrag.ainsert(
            input=merged_content,
            file_paths=file_paths,
            split_by_character=effective_split_char,
            split_by_character_only=effective_split_only,
            ids=ids,
            page_boundaries=pb,
        )
        logger.info(
            f"Inserted {len(clean_chapters)} chapter(s) merged into 1 document in one pipeline call"
        )
    elif isinstance(input, str):
        # Single string input
        detect_and_set_language(lightrag, input, config)
        pb = chapter_page_boundaries[0] if chapter_page_boundaries else None
        await lightrag.ainsert(
            input=input,
            file_paths=file_paths,
            split_by_character=split_by_character,
            split_by_character_only=split_by_character_only,
            ids=ids,
            page_boundaries=pb,
        )
    else:
        logger.warning("No text content to insert")

    logger.info("Text content insertion complete")


async def insert_text_content_with_multimodal_content(
    lightrag,
    input: str | list[str],
    multimodal_content: list[dict[str, any]] | None = None,
    split_by_character: str | None = None,
    split_by_character_only: bool = False,
    ids: str | list[str] | None = None,
    file_paths: str | list[str] | None = None,
    scheme_name: str | None = None,
    config=None,  # RAGAnythingConfig for language detection settings
    chapter_page_boundaries: List[List[Tuple[int, int]]] | None = None,  # per-chapter (start_char_offset, page_number) tuples
):
    """
    Insert text content with multimodal content into LightRAG

    Args:
        lightrag: LightRAG instance
        input: Single document string or list of chapter strings
        multimodal_content: Multimodal content list (optional)
        split_by_character: if split_by_character is not None, split the string by character, if chunk longer than
        chunk_token_size, it will be split again by token size.
        split_by_character_only: if split_by_character_only is True, split the string by character only, when
        split_by_character is None, this parameter is ignored.
        ids: single string of the document ID or list of unique document IDs, if not provided, MD5 hash IDs will be generated
        file_paths: single string of the file path or list of file paths, used for citation
        scheme_name: scheme name (optional)
        config: RAGAnythingConfig instance for language detection settings
        chapter_page_boundaries: List of per-chapter page_boundaries, each being List[(start_char_offset, page_number)]
    """
    logger.info("Starting text content insertion into LightRAG...")

    if isinstance(input, list) and len(input) > 0:
        # 标准化参数：list 形式的 file_paths / ids 都取第一个
        # 因为多章节会被合并为单一字符串，只产生 1 个 doc_id
        if isinstance(file_paths, list):
            file_paths = file_paths[0] if file_paths else None
        if isinstance(ids, list):
            ids = ids[0] if ids else None

        # 过滤空章节
        clean_chapters = [ch for ch in input if ch and ch.strip()]
        if not clean_chapters:
            logger.warning("No text content to insert after cleaning")
            return

        # Detect language from first chapter
        detect_and_set_language(lightrag, clean_chapters[0], config)

        if len(clean_chapters) == 1:
            # 单一文档 → 直接用外部 split_by_character
            merged_content = clean_chapters[0]
            effective_split_char = split_by_character
            effective_split_only = split_by_character_only
            pb = chapter_page_boundaries[0] if chapter_page_boundaries else None
        else:
            # 多章节文档 → 合并为单一字符串，用 CHAPTER_SEPARATOR 切分
            clean_chapters = [ch.replace(CHAPTER_SEPARATOR, "\n\n") for ch in clean_chapters]
            merged_content = CHAPTER_SEPARATOR.join(clean_chapters)
            effective_split_char = CHAPTER_SEPARATOR
            effective_split_only = False  # 大章节超过 chunk_token_size 时再按 token 切

            # 构建全局 page_boundaries
            merged_page_boundaries: List[Tuple[int, int]] = []
            current_offset = 0
            for i, chapter_text in enumerate(clean_chapters):
                chapter_pb = (
                    chapter_page_boundaries[i]
                    if chapter_page_boundaries and i < len(chapter_page_boundaries)
                    else []
                )
                for offset, page_num in chapter_pb:
                    merged_page_boundaries.append((current_offset + offset, page_num))
                current_offset += len(chapter_text) + len(CHAPTER_SEPARATOR)
            pb = merged_page_boundaries if merged_page_boundaries else None

        # 一次 ainsert 调用，多章节合并为单一文档
        try:
            await lightrag.ainsert(
                input=merged_content,
                multimodal_content=multimodal_content,
                file_paths=file_paths,
                split_by_character=effective_split_char,
                split_by_character_only=effective_split_only,
                ids=ids,
                scheme_name=scheme_name,
                page_boundaries=pb,
            )
        except Exception as e:
            logger.info(f"Error: {e}")
            logger.info(
                "If the error is caused by the ainsert function not having a multimodal content parameter, please update the raganything branch of lightrag"
            )
        logger.info(
            f"Inserted {len(clean_chapters)} chapter(s) merged into 1 document with multimodal content in one pipeline call"
        )
    elif isinstance(input, str):
        detect_and_set_language(lightrag, input, config)
        pb = chapter_page_boundaries[0] if chapter_page_boundaries else None
        try:
            await lightrag.ainsert(
                input=input,
                multimodal_content=multimodal_content,
                file_paths=file_paths,
                split_by_character=split_by_character,
                split_by_character_only=split_by_character_only,
                ids=ids,
                scheme_name=scheme_name,
                page_boundaries=pb,
            )
        except Exception as e:
            logger.info(f"Error: {e}")
            logger.info(
                "If the error is caused by the ainsert function not having a multimodal content parameter, please update the raganything branch of lightrag"
            )
    else:
        logger.warning("No text content to insert")

    logger.info("Text content insertion complete")


def get_processor_for_type(modal_processors: Dict[str, Any], content_type: str):
    """
    Get appropriate processor based on content type

    Args:
        modal_processors: Dictionary of available processors
        content_type: Content type

    Returns:
        Corresponding processor instance
    """
    # Direct mapping to corresponding processor
    if content_type == "image":
        return modal_processors.get("image")
    elif content_type == "table":
        return modal_processors.get("table")
    elif content_type == "equation":
        return modal_processors.get("equation")
    else:
        # For other types, use generic processor
        return modal_processors.get("generic")


def get_processor_supports(proc_type: str) -> List[str]:
    """Get processor supported features"""
    supports_map = {
        "image": [
            "Image content analysis",
            "Visual understanding",
            "Image description generation",
            "Image entity extraction",
        ],
        "table": [
            "Table structure analysis",
            "Data statistics",
            "Trend identification",
            "Table entity extraction",
        ],
        "equation": [
            "Mathematical formula parsing",
            "Variable identification",
            "Formula meaning explanation",
            "Formula entity extraction",
        ],
        "generic": [
            "General content analysis",
            "Structured processing",
            "Entity extraction",
        ],
    }
    return supports_map.get(proc_type, ["Basic processing"])

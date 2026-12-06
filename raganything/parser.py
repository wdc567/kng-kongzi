# type: ignore
"""
Generic Document Parser Utility

This module provides functionality for parsing PDF and image documents using MinerU 2.0 library,
and converts the parsing results into markdown and JSON formats

Note: MinerU 2.0 no longer includes LibreOffice document conversion module.
For Office documents (.doc, .docx, .ppt, .pptx), please convert them to PDF format first.
"""

from __future__ import annotations


import json
import argparse
import base64
import os
import subprocess
import tempfile
import logging
import zipfile
from xml.etree import ElementTree
from pathlib import Path
from typing import (
    Dict,
    List,
    Optional,
    Union,
    Tuple,
    Any,
    TypeVar,
)

T = TypeVar("T")


class MineruExecutionError(Exception):
    """catch mineru error"""

    def __init__(self, return_code, error_msg):
        self.return_code = return_code
        self.error_msg = error_msg
        super().__init__(
            f"Mineru command failed with return code {return_code}: {error_msg}"
        )


class Parser:
    """
    Base class for document parsing utilities.

    Defines common functionality and constants for parsing different document types.
    """

    # Define common file formats
    OFFICE_FORMATS = {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}
    IMAGE_FORMATS = {".png", ".jpeg", ".jpg", ".bmp", ".tiff", ".tif", ".gif", ".webp"}
    PLAIN_TEXT_FORMATS = {
        ".txt", ".md", ".rst", ".csv", ".tsv", ".log", ".ini", ".cfg", ".conf",
        ".yaml", ".yml", ".toml", ".json", ".xml", ".html", ".htm",
        ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".hpp",
        ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".sh", ".bash",
        ".zsh", ".fish", ".ps1", ".bat", ".cmd", ".sql", ".r", ".m", ".scala",
        ".vue", ".svelte", ".css", ".scss", ".less", ".tf", ".gradle", ".cmake",
    }

    # Class-level logger
    logger = logging.getLogger(__name__)

    def __init__(self) -> None:
        """Initialize the base parser."""
        pass

    @classmethod
    def convert_office_to_pdf(
        cls, doc_path: Union[str, Path], output_dir: Optional[str] = None
    ) -> Path:
        """
        Convert Office document (.doc, .docx, .ppt, .pptx, .xls, .xlsx) to PDF.
        Requires LibreOffice to be installed.

        Args:
            doc_path: Path to the Office document file
            output_dir: Output directory for the PDF file

        Returns:
            Path to the generated PDF file
        """
        try:
            # Convert to Path object for easier handling
            doc_path = Path(doc_path)
            if not doc_path.exists():
                raise FileNotFoundError(f"Office document does not exist: {doc_path}")

            name_without_suff = doc_path.stem

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = doc_path.parent / "libreoffice_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)

            # Create temporary directory for PDF conversion
            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)

                # Convert to PDF using LibreOffice
                cls.logger.info(
                    f"Converting {doc_path.name} to PDF using LibreOffice..."
                )

                # Prepare subprocess parameters to hide console window on Windows
                import platform

                # Try LibreOffice commands in order of preference
                commands_to_try = ["libreoffice", "soffice"]

                conversion_successful = False
                for cmd in commands_to_try:
                    try:
                        convert_cmd = [
                            cmd,
                            "--headless",
                            "--convert-to",
                            "pdf",
                            "--outdir",
                            str(temp_path),
                            str(doc_path),
                        ]

                        # Prepare conversion subprocess parameters
                        convert_subprocess_kwargs = {
                            "capture_output": True,
                            "text": True,
                            "timeout": 60,  # 60 second timeout
                            "encoding": "utf-8",
                            "errors": "ignore",
                        }

                        # Hide console window on Windows
                        if platform.system() == "Windows":
                            convert_subprocess_kwargs["creationflags"] = (
                                subprocess.CREATE_NO_WINDOW
                            )

                        result = subprocess.run(
                            convert_cmd, **convert_subprocess_kwargs
                        )

                        if result.returncode == 0:
                            conversion_successful = True
                            cls.logger.info(
                                f"Successfully converted {doc_path.name} to PDF using {cmd}"
                            )
                            break
                        else:
                            cls.logger.warning(
                                f"LibreOffice command '{cmd}' failed: {result.stderr}"
                            )
                    except FileNotFoundError:
                        cls.logger.warning(f"LibreOffice command '{cmd}' not found")
                    except subprocess.TimeoutExpired:
                        cls.logger.warning(f"LibreOffice command '{cmd}' timed out")
                    except Exception as e:
                        cls.logger.error(
                            f"LibreOffice command '{cmd}' failed with exception: {e}"
                        )

                if not conversion_successful:
                    raise RuntimeError(
                        f"LibreOffice conversion failed for {doc_path.name}. "
                        f"Please ensure LibreOffice is installed:\n"
                        "- Windows: Download from https://www.libreoffice.org/download/download/\n"
                        "- macOS: brew install --cask libreoffice\n"
                        "- Ubuntu/Debian: sudo apt-get install libreoffice\n"
                        "- CentOS/RHEL: sudo yum install libreoffice\n"
                        "Alternatively, convert the document to PDF manually."
                    )

                # Find the generated PDF
                pdf_files = list(temp_path.glob("*.pdf"))
                if not pdf_files:
                    raise RuntimeError(
                        f"PDF conversion failed for {doc_path.name} - no PDF file generated. "
                        f"Please check LibreOffice installation or try manual conversion."
                    )

                pdf_path = pdf_files[0]
                cls.logger.info(
                    f"Generated PDF: {pdf_path.name} ({pdf_path.stat().st_size} bytes)"
                )

                # Validate the generated PDF
                if pdf_path.stat().st_size < 100:  # Very small file, likely empty
                    raise RuntimeError(
                        "Generated PDF appears to be empty or corrupted. "
                        "Original file may have issues or LibreOffice conversion failed."
                    )

                # Copy PDF to final output directory
                final_pdf_path = base_output_dir / f"{name_without_suff}.pdf"
                import shutil

                shutil.copy2(pdf_path, final_pdf_path)

                return final_pdf_path

        except Exception as e:
            cls.logger.error(f"Error in convert_office_to_pdf: {str(e)}")
            raise

    @classmethod
    def parse_plain_text(cls, file_path: Union[str, Path]) -> List[Dict[str, Any]]:
        """Directly read plain text/code files without MinerU or Docling."""
        file_path = Path(file_path)
        for encoding in ["utf-8", "gbk", "latin-1"]:
            try:
                text = file_path.read_text(encoding=encoding)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        else:
            text = file_path.read_bytes().decode("utf-8", errors="replace")
        if not text.strip():
            return []
        return [{"type": "text", "text": text, "page_idx": 0}]

    @classmethod
    def convert_text_to_pdf(
        cls, text_path: Union[str, Path], output_dir: Optional[str] = None
    ) -> Path:
        """
        Convert text file (.txt, .md) to PDF using ReportLab with full markdown support.

        Args:
            text_path: Path to the text file
            output_dir: Output directory for the PDF file

        Returns:
            Path to the generated PDF file
        """
        try:
            text_path = Path(text_path)
            if not text_path.exists():
                raise FileNotFoundError(f"Text file does not exist: {text_path}")

            # Supported text formats
            supported_text_formats = {".txt", ".md"}
            if text_path.suffix.lower() not in supported_text_formats:
                raise ValueError(f"Unsupported text format: {text_path.suffix}")

            # Read the text content
            try:
                with open(text_path, "r", encoding="utf-8") as f:
                    text_content = f.read()
            except UnicodeDecodeError:
                # Try with different encodings
                for encoding in ["gbk", "latin-1", "cp1252"]:
                    try:
                        with open(text_path, "r", encoding=encoding) as f:
                            text_content = f.read()
                        cls.logger.info(
                            f"Successfully read file with {encoding} encoding"
                        )
                        break
                    except UnicodeDecodeError:
                        continue
                else:
                    raise RuntimeError(
                        f"Could not decode text file {text_path.name} with any supported encoding"
                    )

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = text_path.parent / "reportlab_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = base_output_dir / f"{text_path.stem}.pdf"

            # Convert text to PDF
            cls.logger.info(f"Converting {text_path.name} to PDF...")

            try:
                from reportlab.lib.pagesizes import A4
                from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
                from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
                from reportlab.lib.units import inch
                from reportlab.pdfbase import pdfmetrics
                from reportlab.pdfbase.ttfonts import TTFont

                support_chinese = True
                try:
                    if "WenQuanYi" not in pdfmetrics.getRegisteredFontNames():
                        if not Path(
                            "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc"
                        ).exists():
                            support_chinese = False
                            cls.logger.warning(
                                "WenQuanYi font not found at /usr/share/fonts/wqy-microhei/wqy-microhei.ttc. Chinese characters may not render correctly."
                            )
                        else:
                            pdfmetrics.registerFont(
                                TTFont(
                                    "WenQuanYi",
                                    "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
                                )
                            )
                except Exception as e:
                    support_chinese = False
                    cls.logger.warning(
                        f"Failed to register WenQuanYi font: {e}. Chinese characters may not render correctly."
                    )

                # Create PDF document
                doc = SimpleDocTemplate(
                    str(pdf_path),
                    pagesize=A4,
                    leftMargin=inch,
                    rightMargin=inch,
                    topMargin=inch,
                    bottomMargin=inch,
                )

                # Get styles
                styles = getSampleStyleSheet()
                normal_style = styles["Normal"]
                heading_style = styles["Heading1"]
                if support_chinese:
                    normal_style.fontName = "WenQuanYi"
                    heading_style.fontName = "WenQuanYi"

                # Try to register a font that supports Chinese characters
                try:
                    # Try to use system fonts that support Chinese
                    import platform

                    system = platform.system()
                    if system == "Windows":
                        # Try common Windows fonts
                        for font_name in ["SimSun", "SimHei", "Microsoft YaHei"]:
                            try:
                                from reportlab.pdfbase.cidfonts import (
                                    UnicodeCIDFont,
                                )

                                pdfmetrics.registerFont(UnicodeCIDFont(font_name))
                                normal_style.fontName = font_name
                                heading_style.fontName = font_name
                                break
                            except Exception:
                                continue
                    elif system == "Darwin":  # macOS
                        for font_name in ["STSong-Light", "STHeiti"]:
                            try:
                                from reportlab.pdfbase.cidfonts import (
                                    UnicodeCIDFont,
                                )

                                pdfmetrics.registerFont(UnicodeCIDFont(font_name))
                                normal_style.fontName = font_name
                                heading_style.fontName = font_name
                                break
                            except Exception:
                                continue
                except Exception:
                    pass  # Use default fonts if Chinese font setup fails

                # Build content
                story = []

                # Handle markdown or plain text
                if text_path.suffix.lower() == ".md":
                    # Handle markdown content - simplified implementation
                    lines = text_content.split("\n")
                    for line in lines:
                        line = line.strip()
                        if not line:
                            story.append(Spacer(1, 12))
                            continue

                        # Headers
                        if line.startswith("#"):
                            level = len(line) - len(line.lstrip("#"))
                            header_text = line.lstrip("#").strip()
                            if header_text:
                                header_style = ParagraphStyle(
                                    name=f"Heading{level}",
                                    parent=heading_style,
                                    fontSize=max(16 - level, 10),
                                    spaceAfter=8,
                                    spaceBefore=16 if level <= 2 else 12,
                                )
                                story.append(Paragraph(header_text, header_style))
                        else:
                            # Regular text
                            story.append(Paragraph(line, normal_style))
                            story.append(Spacer(1, 6))
                else:
                    # Handle plain text files (.txt)
                    cls.logger.info(
                        f"Processing plain text file with {len(text_content)} characters..."
                    )

                    # Split text into lines and process each line
                    lines = text_content.split("\n")
                    line_count = 0

                    for line in lines:
                        line = line.rstrip()
                        line_count += 1

                        # Empty lines
                        if not line.strip():
                            story.append(Spacer(1, 6))
                            continue

                        # Regular text lines
                        # Escape special characters for ReportLab
                        safe_line = (
                            line.replace("&", "&amp;")
                            .replace("<", "&lt;")
                            .replace(">", "&gt;")
                        )

                        # Create paragraph
                        story.append(Paragraph(safe_line, normal_style))
                        story.append(Spacer(1, 3))

                    cls.logger.info(f"Added {line_count} lines to PDF")

                    # If no content was added, add a placeholder
                    if not story:
                        story.append(Paragraph("(Empty text file)", normal_style))

                # Build PDF
                doc.build(story)
                cls.logger.info(
                    f"Successfully converted {text_path.name} to PDF ({pdf_path.stat().st_size / 1024:.1f} KB)"
                )

            except ImportError:
                raise RuntimeError(
                    "reportlab is required for text-to-PDF conversion. "
                    "Please install it using: pip install reportlab"
                )
            except Exception as e:
                raise RuntimeError(
                    f"Failed to convert text file {text_path.name} to PDF: {str(e)}"
                )

            # Validate the generated PDF
            if not pdf_path.exists() or pdf_path.stat().st_size < 100:
                raise RuntimeError(
                    f"PDF conversion failed for {text_path.name} - generated PDF is empty or corrupted."
                )

            return pdf_path

        except Exception as e:
            cls.logger.error(f"Error in convert_text_to_pdf: {str(e)}")
            raise

    @classmethod
    def _process_inline_markdown(cls, text: str) -> str:
        """
        Process inline markdown formatting (bold, italic, code, links)

        Args:
            text: Raw text with markdown formatting

        Returns:
            Text with ReportLab markup
        """
        import re

        # Escape special characters for ReportLab
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        # Bold text: **text** or __text__
        text = re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", text)
        text = re.sub(r"__(.*?)__", r"<b>\1</b>", text)

        # Italic text: *text* or _text_ (but not in the middle of words)
        text = re.sub(r"(?<!\w)\*([^*\n]+?)\*(?!\w)", r"<i>\1</i>", text)
        text = re.sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"<i>\1</i>", text)

        # Inline code: `code`
        text = re.sub(
            r"`([^`]+?)`",
            r'<font name="Courier" size="9" color="darkred">\1</font>',
            text,
        )

        # Links: [text](url) - convert to text with URL annotation
        def link_replacer(match):
            link_text = match.group(1)
            url = match.group(2)
            return f'<link href="{url}" color="blue"><u>{link_text}</u></link>'

        text = re.sub(r"\[([^\]]+?)\]\(([^)]+?)\)", link_replacer, text)

        # Strikethrough: ~~text~~
        text = re.sub(r"~~(.*?)~~", r"<strike>\1</strike>", text)

        return text

    def parse_pdf(
        self,
        pdf_path: Union[str, Path],
        output_dir: Optional[str] = None,
        method: str = "auto",
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Abstract method to parse PDF document.
        Must be implemented by subclasses.

        Args:
            pdf_path: Path to the PDF file
            output_dir: Output directory path
            method: Parsing method (auto, txt, ocr)
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for parser-specific command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        raise NotImplementedError("parse_pdf must be implemented by subclasses")

    def parse_image(
        self,
        image_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Abstract method to parse image document.
        Must be implemented by subclasses.

        Note: Different parsers may support different image formats.
        Check the specific parser's documentation for supported formats.

        Args:
            image_path: Path to the image file
            output_dir: Output directory path
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for parser-specific command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        raise NotImplementedError("parse_image must be implemented by subclasses")

    def parse_document(
        self,
        file_path: Union[str, Path],
        method: str = "auto",
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Abstract method to parse a document.
        Must be implemented by subclasses.

        Args:
            file_path: Path to the file to be parsed
            method: Parsing method (auto, txt, ocr)
            output_dir: Output directory path
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for parser-specific command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        raise NotImplementedError("parse_document must be implemented by subclasses")

    def check_installation(self) -> bool:
        """
        Abstract method to check if the parser is properly installed.
        Must be implemented by subclasses.

        Returns:
            bool: True if installation is valid, False otherwise
        """
        raise NotImplementedError(
            "check_installation must be implemented by subclasses"
        )


class MineruParser(Parser):
    """
    MinerU 2.0 document parsing utility class

    Supports parsing PDF and image documents, converting the content into structured data
    and generating markdown and JSON output.

    Note: Office documents are no longer directly supported. Please convert them to PDF first.
    """

    __slots__ = ()

    # Class-level logger
    logger = logging.getLogger(__name__)
    
    # Class-level storage for progress updates from synchronous parsing
    _progress_updates_store: dict[str, list] = {}

    def __init__(self) -> None:
        """Initialize MineruParser"""
        super().__init__()

    @classmethod
    def _convert_via_service(
        cls,
        input_path: Union[str, Path],
        output_dir: Union[str, Path],
        file_stem: str,
        api_url: str,
        method: str = "auto",
        lang: Optional[str] = None,
        start_page: Optional[int] = None,
        end_page: Optional[int] = None,
        formula: bool = True,
        table: bool = True,
        current_file: str = None,
    ) -> dict:
        """Parse document using a remote MinerU API server via httpx.

        Calls ``POST /file_parse`` on the MinerU API, saves the results to
        the same directory structure that the CLI produces, so that
        ``_read_output_files()`` can be reused unchanged.

        Returns:
            dict: Progress information (same shape as CLI mode)
        """
        import httpx
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        url = f"{api_url.rstrip('/')}/file_parse"
        input_path = Path(input_path)

        # Build form data matching MinerU API params
        data = {
            "backend": "pipeline",
            "parse_method": method,
            "formula_enable": str(formula).lower(),
            "table_enable": str(table).lower(),
            "return_md": "true",
            "return_content_list": "true",
            "return_images": "true",
        }
        if lang:
            data["lang_list"] = lang
        if start_page is not None:
            data["start_page_id"] = str(start_page)
        if end_page is not None:
            data["end_page_id"] = str(end_page)

        cls.logger.info(f"Converting {input_path.name} via remote MinerU API at {api_url}")

        # Report initial progress
        if current_file:
            progress_updates = []
            progress_updates.append({
                'current_file': current_file,
                'current_file_stage': 'parsing',
                'current_file_stage_progress': 10,
                'parsing_stage': 'remote_api',
                'parsing_stage_progress': 0.0,
                'parsing_cumulative_progress': 0.0,
                'parsing_current': 0,
                'parsing_total': 0,
            })
            MineruParser._progress_updates_store[current_file] = progress_updates

        try:
            with open(input_path, "rb") as f:
                files = {"files": (input_path.name, f)}
                response = httpx.post(
                    url,
                    data=data,
                    files=files,
                    timeout=httpx.Timeout(6000.0, connect=30.0),
                    verify=False,
                )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise RuntimeError(
                f"MinerU API returned HTTP {e.response.status_code}: {e.response.text[:500]}"
            ) from e
        except httpx.ConnectError as e:
            raise RuntimeError(
                f"Cannot connect to MinerU API at {api_url}: {e}"
            ) from e
        except httpx.TimeoutException as e:
            raise RuntimeError(
                f"MinerU API request timed out for {input_path.name}: {e}"
            ) from e

        result = response.json()

        # Extract per-file result — keyed by file stem
        file_results = result.get("results", {})
        file_result = file_results.get(file_stem) or file_results.get(input_path.stem)
        if not file_result:
            # Try first entry if stem-based lookup failed
            if file_results:
                file_result = next(iter(file_results.values()))
            else:
                raise RuntimeError(
                    f"MinerU API returned no results for {input_path.name}. "
                    f"Response keys: {list(result.keys())}"
                )

        # Determine output subdirectory — same structure CLI produces
        method_dir = method
        if method == "auto":
            response_backend = result.get("backend", "")
            # Keep the output path aligned with _read_output_files().  The
            # pipeline backend still represents an automatic parse, while the
            # hybrid backend uses MinerU's historical ``hybrid_auto`` folder.
            if response_backend == "hybrid-auto-engine":
                method_dir = "hybrid_auto"
            elif response_backend.startswith("vlm-"):
                method_dir = "vlm"

        file_output_dir = Path(output_dir) / file_stem / method_dir
        file_output_dir.mkdir(parents=True, exist_ok=True)

        # Save markdown
        md_content = file_result.get("md_content", "")
        if md_content:
            md_file = file_output_dir / f"{file_stem}.md"
            md_file.write_text(md_content, encoding="utf-8")

        # Save content_list JSON
        content_list_raw = file_result.get("content_list")
        if content_list_raw:
            json_file = file_output_dir / f"{file_stem}_content_list.json"
            # content_list from API is a JSON string — parse and re-save for consistency
            if isinstance(content_list_raw, str):
                try:
                    content_list_data = json.loads(content_list_raw)
                except json.JSONDecodeError:
                    content_list_data = content_list_raw
            else:
                content_list_data = content_list_raw
            json_file.write_text(
                json.dumps(content_list_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        # Save images from base64 data URIs
        images_dict = file_result.get("images", {})
        if images_dict:
            images_dir = file_output_dir / "images"
            images_dir.mkdir(parents=True, exist_ok=True)
            for img_filename, data_uri in images_dict.items():
                try:
                    if data_uri.startswith("data:"):
                        # Parse data URI: "data:image/png;base64,<base64>"
                        header, b64_data = data_uri.split(",", 1)
                        img_bytes = base64.b64decode(b64_data)
                    else:
                        img_bytes = base64.b64decode(data_uri)
                    img_path = images_dir / img_filename
                    img_path.write_bytes(img_bytes)
                    cls.logger.debug(f"Saved image: {img_path}")
                except Exception as e:
                    cls.logger.warning(f"Failed to save image {img_filename}: {e}")

        cls.logger.info(
            f"Remote MinerU conversion complete, saved to {file_output_dir}"
        )

        # Report final progress
        if current_file:
            progress_updates = MineruParser._progress_updates_store.get(current_file, [])
            progress_updates.append({
                'current_file': current_file,
                'current_file_stage': 'parsing',
                'current_file_stage_progress': 40,
                'parsing_stage': 'completed',
                'parsing_stage_progress': 100.0,
                'parsing_cumulative_progress': 100.0,
                'parsing_current': 0,
                'parsing_total': 0,
            })
            MineruParser._progress_updates_store[current_file] = progress_updates

        return {
            "total_pages": 0,
            "pages_processed": 0,
            "progress_updates": MineruParser._progress_updates_store.get(current_file, []),
        }

    @classmethod
    def _run_mineru_command(
        cls,
        input_path: Union[str, Path],
        output_dir: Union[str, Path],
        method: str = "auto",
        lang: Optional[str] = None,
        backend: Optional[str] = None,
        start_page: Optional[int] = None,
        end_page: Optional[int] = None,
        formula: bool = True,
        table: bool = True,
        device: Optional[str] = None,
        source: Optional[str] = None,
        vlm_url: Optional[str] = None,
        api_url: Optional[str] = None,
        current_file: str = None,  # Current file path for progress reporting
    ) -> dict:
        """
        Run mineru command line tool or remote MinerU API

        Args:
            input_path: Path to input file or directory
            output_dir: Output directory path
            method: Parsing method (auto, txt, ocr)
            lang: Document language for OCR optimization
            backend: Parsing backend
            start_page: Starting page number (0-based)
            end_page: Ending page number (0-based)
            formula: Enable formula parsing
            table: Enable table parsing
            device: Inference device
            source: Model source
            vlm_url: When the backend is `vlm-sglang-client`, you need to specify the server_url
            api_url: MinerU API server URL. When set, uses httpx to call the remote API directly.
            current_file: Current file path for progress reporting

        Returns:
            dict: Progress information including total_pages, pages_processed
        """
        # Remote API mode — call MinerU API via httpx (no CLI needed)
        if api_url:
            input_path = Path(input_path)
            return cls._convert_via_service(
                input_path=input_path,
                output_dir=output_dir,
                file_stem=input_path.stem,
                api_url=api_url,
                method=method,
                lang=lang,
                start_page=start_page,
                end_page=end_page,
                formula=formula,
                table=table,
                current_file=current_file,
            )

        # Clear progress updates for this file at the start
        if current_file:
            cls._progress_updates_store[current_file] = []
            cls.logger.debug(f"Cleared progress store for: {current_file}")

        MINERU_EXE = os.environ.get("KNG_MINERU_EXE", "mineru")
        cmd = [
            MINERU_EXE,
            "-p",
            str(input_path),
            "-o",
            str(output_dir),
            "-m",
            method,
        ]

        if backend:
            cmd.extend(["-b", backend])
        if source:
            cmd.extend(["--source", source])
        if lang:
            cmd.extend(["-l", lang])
        if start_page is not None:
            cmd.extend(["-s", str(start_page)])
        if end_page is not None:
            cmd.extend(["-e", str(end_page)])
        if not formula:
            cmd.extend(["-f", "false"])
        if not table:
            cmd.extend(["-t", "false"])
        if device:
            cmd.extend(["-d", device])
        if vlm_url:
            cmd.extend(["-u", vlm_url])

        output_lines = []
        error_lines = []

        try:
            # Prepare subprocess parameters to hide console window on Windows
            import platform
            import threading
            from queue import Queue, Empty

            # Log the command being executed
            cls.logger.info(f"Executing mineru command: {' '.join(cmd)}")

            subprocess_kwargs = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "ignore",
                "bufsize": 1,  # Line buffered
            }

            # Hide console window on Windows
            if platform.system() == "Windows":
                subprocess_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            # Function to read output from subprocess and add to queue
            def enqueue_output(pipe, queue, prefix):
                try:
                    for line in iter(pipe.readline, ""):
                        if line.strip():  # Only add non-empty lines
                            queue.put((prefix, line.strip()))
                    pipe.close()
                except Exception as e:
                    queue.put((prefix, f"Error reading {prefix}: {e}"))

            # Start subprocess
            process = subprocess.Popen(cmd, **subprocess_kwargs)

            # Create queues for stdout and stderr
            stdout_queue = Queue()
            stderr_queue = Queue()

            # Start threads to read output
            stdout_thread = threading.Thread(
                target=enqueue_output, args=(process.stdout, stdout_queue, "STDOUT")
            )
            stderr_thread = threading.Thread(
                target=enqueue_output, args=(process.stderr, stderr_queue, "STDERR")
            )

            stdout_thread.daemon = True
            stderr_thread.daemon = True
            stdout_thread.start()
            stderr_thread.start()

            # Progress tracking variables
            total_pages = None
            current_page = 0
            last_reported_page = -1
            last_current = -1  # Track last reported current value
            
            # Cumulative progress tracking across stages
            seen_stages = []  # List of stages seen in order
            last_stage_name = ""
            stage_progress_store = {}  # stage_name -> max_percentage reached

            # Store progress updates for later processing
            progress_updates = []

            # Progress bar pattern: "Stage Name: XX%|█████     | current/total [time]"
            # Examples: "Layout Predict:  50%|█████     | 192/384 [00:04<06:12,  1.02it/s]"
            import re
            progress_pattern = re.compile(r'^(.+?):\s+(\d+)%\s*\|.*?\|\s*(\d+)/(\d+)')

            # Helper function to store progress update for later processing
            def _store_progress_update(stage_name: str, percentage: int, current: int, total: int):
                """Store progress update for later processing with cumulative progress"""
                nonlocal last_current, last_stage_name, seen_stages, stage_progress_store
                if not current_file:
                    return
                try:
                    # Track stage changes
                    stage_changed = False
                    if stage_name != last_stage_name and last_stage_name:
                        # Stage changed - record the completed stage
                        if last_stage_name not in seen_stages:
                            seen_stages.append(last_stage_name)
                            stage_changed = True
                            cls.logger.info(f"Stage changed: {last_stage_name} -> {stage_name}, completed stages: {len(seen_stages)}")
                    # First stage detection - add to seen_stages if this is the first stage
                    elif stage_name not in seen_stages and last_stage_name == "":
                        seen_stages.append(stage_name)
                        stage_changed = True
                        cls.logger.info(f"First stage started: {stage_name}, completed stages: {len(seen_stages)}")

                    last_stage_name = stage_name

                    # Track max progress for each stage
                    if stage_name not in stage_progress_store:
                        stage_progress_store[stage_name] = percentage
                    else:
                        stage_progress_store[stage_name] = max(stage_progress_store[stage_name], percentage)

                    # Store update if current value changed OR stage changed
                    if current != last_current or stage_changed:
                        # Cumulative progress calculation using asymptotic algorithm
                        # Formula: progress = 100 * (1 - 1/(n+1)^k)
                        # This ensures progress increases with each stage but never reaches 100%
                        # k=1.0 controls the growth rate:
                        #   n=1: 50%, n=2: ~67%, n=3: 75%, n=4: 80%, n=10: ~91%
                        # Within each stage, progress grows based on current/total ratio

                        completed_stages = len(seen_stages)
                        completed_stages_count = completed_stages - 1  # Exclude current stage
                        k = 1.0  # Growth rate parameter
                        
                        # Base progress from fully completed stages
                        base_progress = 100 * (1 - 1 / (completed_stages_count + 1) ** k)
                        
                        # Progress when current stage also completes
                        next_progress = 100 * (1 - 1 / (completed_stages_count + 2) ** k)
                        
                        # Current stage's contribution within its range
                        # Use current/total for smooth progress within the stage
                        stage_range = next_progress - base_progress
                        current_stage_ratio = current / total if total > 0 else 0
                        current_contribution = current_stage_ratio * stage_range
                        
                        # Total cumulative progress
                        cumulative_progress = base_progress + current_contribution

                        # Ensure progress always increases
                        if progress_updates:
                            last_cumulative = progress_updates[-1].get('parsing_cumulative_progress', 0)
                            if cumulative_progress <= last_cumulative:
                                cumulative_progress = last_cumulative + 0.1

                        # Calculate current stage progress as percentage
                        stage_progress_pct = (current / total) * 100 if total > 0 else 0

                        # Calculate mapped progress (10-40% range for parsing stage) based on cumulative progress
                        mapped_progress = 10 + (cumulative_progress * 0.3)

                        update = {
                            'current_file': current_file,
                            'current_file_stage': 'parsing',
                            'current_file_stage_progress': mapped_progress,
                            'parsing_stage': stage_name.strip(),
                            'parsing_stage_progress': stage_progress_pct,  # Current stage progress (0-100%)
                            'parsing_cumulative_progress': cumulative_progress,  # Cumulative progress across all stages
                            'parsing_current': current,
                            'parsing_total': total,
                        }
                        progress_updates.append(update)
                        # Also store in class-level store for later retrieval
                        MineruParser._progress_updates_store[current_file] = progress_updates
                        last_current = current
                        cls.logger.info(f"[Parser] Stage update: stage='{stage_name.strip()}', stage_progress={stage_progress_pct:.1f}%, cumulative={cumulative_progress:.1f}%, seen={seen_stages}")
                except Exception as e:
                    cls.logger.debug(f"Could not store progress update: {e}")

            # Process output in real time
            while process.poll() is None:
                # Check stdout queue
                try:
                    while True:
                        prefix, line = stdout_queue.get_nowait()
                        output_lines.append(line)
                        # Log mineru output with INFO level, prefixed with [MinerU]
                        cls.logger.info(f"[MinerU] {line}")

                        # Parse progress from mineru output
                        if current_file:
                            # Try to extract total pages
                            if total_pages is None:
                                total_match = re.search(r'[Tt]otal\s*(?:pages?)?\s*[:\s]\s*(\d+)', line)
                                if total_match:
                                    total_pages = int(total_match.group(1))
                                    cls.logger.debug(f"Detected total pages: {total_pages}")

                            # Check for progress bar pattern: "Stage Name: XX%|bar| current/total [time]"
                            progress_match = progress_pattern.match(line)
                            if progress_match:
                                stage_name = progress_match.group(1)
                                percentage = int(progress_match.group(2))
                                current_val = int(progress_match.group(3))
                                total_val = int(progress_match.group(4))

                                cls.logger.debug(
                                    f"Parsing progress: stage={stage_name}, "
                                    f"{percentage}%, {current_val}/{total_val}"
                                )
                                _store_progress_update(stage_name, percentage, current_val, total_val)

                            # Also try simple page-based progress as fallback
                            elif total_pages:
                                page_match = re.search(r'[Pp]rocess(?:ing|ed)?\s*(?:page)?\s*[:\s]?\s*(\d+)', line)
                                if page_match:
                                    page_num = int(page_match.group(1))
                                    if page_num > current_page:
                                        current_page = page_num
                                        if current_page != last_reported_page:
                                            last_reported_page = current_page
                                            progress = (current_page / total_pages) * 100
                                            stage_progress = 10 + (progress * 0.3)
                                            if abs(stage_progress - last_reported_progress) > 1:
                                                cls.logger.debug(f"Parsing progress (page): {current_page}/{total_pages} ({stage_progress:.1f}%)")
                                                _store_progress_update("Processing", int(progress), current_page, total_pages)
                                                last_reported_progress = stage_progress

                except Empty:
                    pass

                # Check stderr queue
                try:
                    while True:
                        prefix, line = stderr_queue.get_nowait()
                        # Log mineru errors with WARNING level
                        if "warning" in line.lower():
                            cls.logger.warning(f"[MinerU] {line}")
                        elif "error" in line.lower():
                            cls.logger.error(f"[MinerU] {line}")
                            error_message = line.split("\n")[0]
                            error_lines.append(error_message)
                        else:
                            cls.logger.info(f"[MinerU] {line}")
                            # Also check stderr for progress info
                            if current_file:
                                progress_match = progress_pattern.match(line)
                                if progress_match:
                                    stage_name = progress_match.group(1)
                                    percentage = int(progress_match.group(2))
                                    current_val = int(progress_match.group(3))
                                    total_val = int(progress_match.group(4))
                                    cls.logger.debug(f"Parsing progress (stderr): stage={stage_name}, {percentage}%")
                                    _store_progress_update(stage_name, percentage, current_val, total_val)
                except Empty:
                    pass

                # Small delay to prevent busy waiting
                import time

                time.sleep(0.1)

            # Process any remaining output after process completion
            try:
                while True:
                    prefix, line = stdout_queue.get_nowait()
                    output_lines.append(line)
                    cls.logger.info(f"[MinerU] {line}")
            except Empty:
                pass

            try:
                while True:
                    prefix, line = stderr_queue.get_nowait()
                    if "warning" in line.lower():
                        cls.logger.warning(f"[MinerU] {line}")
                    elif "error" in line.lower():
                        cls.logger.error(f"[MinerU] {line}")
                        error_message = line.split("\n")[0]
                        error_lines.append(error_message)
                    else:
                        cls.logger.info(f"[MinerU] {line}")
            except Empty:
                pass

            # Wait for process to complete and get return code
            return_code = process.wait()

            # Wait for threads to finish
            stdout_thread.join(timeout=5)
            stderr_thread.join(timeout=5)

            if return_code != 0 or error_lines:
                cls.logger.info("[MinerU] Command executed failed")
                # On error, still add a final update to signal completion
                if current_file:
                    # Get the last cumulative progress to ensure continuity
                    last_cumulative = 0
                    if progress_updates:
                        last_cumulative = progress_updates[-1].get('parsing_cumulative_progress', 0)
                    
                    final_update = {
                        'current_file': current_file,
                        'current_file_stage': 'parsing',
                        'current_file_stage_progress': 40,
                        'parsing_stage': 'failed',
                        'parsing_stage_progress': 0.0,
                        'parsing_cumulative_progress': last_cumulative,  # Maintain last cumulative progress
                        'parsing_current': current_page,
                        'parsing_total': total_pages if total_pages else 0,
                        'error': error_lines[0] if error_lines else f"Return code: {return_code}",
                    }
                    progress_updates.append(final_update)
                    MineruParser._progress_updates_store[current_file] = progress_updates
                    cls.logger.info(f"[Parser] Parsing failed at {current_page}/{total_pages if total_pages else 0} pages, cumulative={last_cumulative:.1f}%")
                raise MineruExecutionError(return_code, error_lines)
            else:
                cls.logger.info("[MinerU] Command executed successfully")

                # Add final 100% progress update after successful parsing completion
                if current_file:
                    # Get the last cumulative progress to ensure we continue from where we left off
                    last_cumulative = 0
                    if progress_updates:
                        last_cumulative = progress_updates[-1].get('parsing_cumulative_progress', 0)
                    
                    final_update = {
                        'current_file': current_file,
                        'current_file_stage': 'parsing',
                        'current_file_stage_progress': 40,  # Parsing complete (100% within parsing)
                        'parsing_stage': 'completed',
                        'parsing_stage_progress': 100.0,  # Set to 100% on completion
                        'parsing_cumulative_progress': 100.0,  # Set to 100% on completion
                        'parsing_current': total_pages if total_pages else 0,
                        'parsing_total': total_pages if total_pages else 0,
                    }
                    progress_updates.append(final_update)
                    # Store the update and ensure it's visible to the polling task
                    MineruParser._progress_updates_store[current_file] = progress_updates
                    cls.logger.info(f"[Parser] Parsing completed: 100%, cumulative={final_update['parsing_cumulative_progress']:.1f}%")

            # Return progress information including all stored updates
            return {
                "total_pages": total_pages if total_pages else 0,
                "pages_processed": current_page,
                "progress_updates": progress_updates,  # List of progress updates to apply
            }

        except MineruExecutionError:
            raise
        except subprocess.CalledProcessError as e:
            cls.logger.error(f"Error running mineru subprocess command: {e}")
            cls.logger.error(f"Command: {' '.join(cmd)}")
            cls.logger.error(f"Return code: {e.returncode}")
            raise
        except FileNotFoundError:
            raise RuntimeError(
                "mineru command not found. Please ensure MinerU 2.0 is properly installed:\n"
                "pip install -U 'mineru[core]' or uv pip install -U 'mineru[core]'"
            )
        except Exception as e:
            error_message = f"Unexpected error running mineru command: {e}"
            cls.logger.error(error_message)
            raise RuntimeError(error_message) from e

    @classmethod
    def _read_output_files(
        cls, output_dir: Path, file_stem: str, method: str = "auto"
    ) -> Tuple[List[Dict[str, Any]], str]:
        """
        Read the output files generated by mineru

        Args:
            output_dir: Output directory
            file_stem: File name without extension

        Returns:
            Tuple containing (content list JSON, Markdown text)
        """
        # MinerU's hybrid pipeline prefixes the requested parse method in its
        # output directory (for example ``hybrid_auto`` and ``hybrid_ocr``).
        # Keep the plain method first for compatibility with other backends.
        method_candidates = [method]
        hybrid_method = f"hybrid_{method}"
        if hybrid_method not in method_candidates:
            method_candidates.append(hybrid_method)

        # Look for the generated files
        md_file = output_dir / f"{file_stem}.md"
        json_file = output_dir / f"{file_stem}_content_list.json"
        images_base_dir = output_dir  # Base directory for images

        file_stem_subdir = output_dir / file_stem
        if file_stem_subdir.exists():
            for candidate in method_candidates:
                candidate_dir = file_stem_subdir / candidate
                candidate_json = candidate_dir / f"{file_stem}_content_list.json"
                candidate_md = candidate_dir / f"{file_stem}.md"
                if candidate_json.exists() or candidate_md.exists():
                    md_file = candidate_md
                    json_file = candidate_json
                    images_base_dir = candidate_dir
                    break

        # Read markdown content
        md_content = ""
        if md_file.exists():
            try:
                with open(md_file, "r", encoding="utf-8") as f:
                    md_content = f.read()
            except Exception as e:
                cls.logger.warning(f"Could not read markdown file {md_file}: {e}")

        # Read JSON content list
        content_list = []
        if json_file.exists():
            try:
                with open(json_file, "r", encoding="utf-8") as f:
                    content_list = json.load(f)

                # Always fix relative paths in content_list to absolute paths
                cls.logger.info(
                    f"Fixing image paths in {json_file} with base directory: {images_base_dir}"
                )
                for item in content_list:
                    if isinstance(item, dict):
                        for field_name in [
                            "img_path",
                            "table_img_path",
                            "equation_img_path",
                        ]:
                            if field_name in item and item[field_name]:
                                img_path = item[field_name]
                                absolute_img_path = (
                                    images_base_dir / img_path
                                ).resolve()
                                item[field_name] = str(absolute_img_path)
                                cls.logger.debug(
                                    f"Updated {field_name}: {img_path} -> {item[field_name]}"
                                )

            except Exception as e:
                cls.logger.warning(f"Could not read JSON file {json_file}: {e}")

        return content_list, md_content

    def parse_pdf(
        self,
        pdf_path: Union[str, Path],
        output_dir: Optional[str] = None,
        method: str = "auto",
        lang: Optional[str] = None,
        current_file: str = None,  # Used for progress tracking
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse PDF document using MinerU 2.0

        Args:
            pdf_path: Path to the PDF file
            output_dir: Output directory path
            method: Parsing method (auto, txt, ocr)
            lang: Document language for OCR optimization
            current_file: Current file path for progress tracking
            **kwargs: Additional parameters for mineru command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert to Path object for easier handling
            pdf_path = Path(pdf_path)
            if not pdf_path.exists():
                raise FileNotFoundError(f"PDF file does not exist: {pdf_path}")

            name_without_suff = pdf_path.stem

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = pdf_path.parent / "mineru_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)

            # Run mineru command (progress updates are stored but not applied here)
            self._run_mineru_command(
                input_path=pdf_path,
                output_dir=base_output_dir,
                method=method,
                lang=lang,
                current_file=current_file,
                **kwargs,
            )

            # Read the generated output files
            backend = kwargs.get("backend", "")
            if backend.startswith("vlm-"):
                method = "vlm"

            content_list, _ = self._read_output_files(
                base_output_dir, name_without_suff, method=method
            )
            return content_list

        except MineruExecutionError:
            raise
        except Exception as e:
            self.logger.error(f"Error in parse_pdf: {str(e)}")
            raise

    def parse_image(
        self,
        image_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        current_file: str = None,  # Used for progress tracking
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse image document using MinerU 2.0

        Note: MinerU 2.0 natively supports .png, .jpeg, .jpg formats.
        Other formats (.bmp, .tiff, .tif, etc.) will be automatically converted to .png.

        Args:
            image_path: Path to the image file
            output_dir: Output directory path
            lang: Document language for OCR optimization
            current_file: Current file path for progress tracking
            **kwargs: Additional parameters for mineru command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert to Path object for easier handling
            image_path = Path(image_path)
            if not image_path.exists():
                raise FileNotFoundError(f"Image file does not exist: {image_path}")

            # Supported image formats by MinerU 2.0
            mineru_supported_formats = {".png", ".jpeg", ".jpg"}

            # All supported image formats (including those we can convert)
            all_supported_formats = {
                ".png",
                ".jpeg",
                ".jpg",
                ".bmp",
                ".tiff",
                ".tif",
                ".gif",
                ".webp",
            }

            ext = image_path.suffix.lower()
            if ext not in all_supported_formats:
                raise ValueError(
                    f"Unsupported image format: {ext}. Supported formats: {', '.join(all_supported_formats)}"
                )

            # Determine the actual image file to process
            actual_image_path = image_path
            temp_converted_file = None

            # If format is not natively supported by MinerU, convert it
            if ext not in mineru_supported_formats:
                self.logger.info(
                    f"Converting {ext} image to PNG for MinerU compatibility..."
                )

                try:
                    from PIL import Image
                except ImportError:
                    raise RuntimeError(
                        "PIL/Pillow is required for image format conversion. "
                        "Please install it using: pip install Pillow"
                    )

                # Create temporary directory for conversion
                temp_dir = Path(tempfile.mkdtemp())
                temp_converted_file = temp_dir / f"{image_path.stem}_converted.png"

                try:
                    # Open and convert image
                    with Image.open(image_path) as img:
                        # Handle different image modes
                        if img.mode in ("RGBA", "LA", "P"):
                            # For images with transparency or palette, convert to RGB first
                            if img.mode == "P":
                                img = img.convert("RGBA")

                            # Create white background for transparent images
                            background = Image.new("RGB", img.size, (255, 255, 255))
                            if img.mode == "RGBA":
                                background.paste(
                                    img, mask=img.split()[-1]
                                )  # Use alpha channel as mask
                            else:
                                background.paste(img)
                            img = background
                        elif img.mode not in ("RGB", "L"):
                            # Convert other modes to RGB
                            img = img.convert("RGB")

                        # Save as PNG
                        img.save(temp_converted_file, "PNG", optimize=True)
                        self.logger.info(
                            f"Successfully converted {image_path.name} to PNG ({temp_converted_file.stat().st_size / 1024:.1f} KB)"
                        )

                        actual_image_path = temp_converted_file

                except Exception as e:
                    if temp_converted_file and temp_converted_file.exists():
                        temp_converted_file.unlink()
                    raise RuntimeError(
                        f"Failed to convert image {image_path.name}: {str(e)}"
                    )

            name_without_suff = image_path.stem

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = image_path.parent / "mineru_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)

            try:
                # Run mineru command (images are processed with OCR method)
                self._run_mineru_command(
                    input_path=actual_image_path,
                    output_dir=base_output_dir,
                    method="ocr",  # Images require OCR method
                    lang=lang,
                    **kwargs,
                )

                # Read the generated output files
                content_list, _ = self._read_output_files(
                    base_output_dir, name_without_suff, method="ocr"
                )
                return content_list

            except MineruExecutionError:
                raise

            finally:
                # Clean up temporary converted file if it was created
                if temp_converted_file and temp_converted_file.exists():
                    try:
                        temp_converted_file.unlink()
                        temp_converted_file.parent.rmdir()  # Remove temp directory if empty
                    except Exception:
                        pass  # Ignore cleanup errors

        except Exception as e:
            self.logger.error(f"Error in parse_image: {str(e)}")
            raise

    def parse_office_doc(
        self,
        doc_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        current_file: str = None,  # Used for progress tracking
        method: str = "auto",
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse office document by first converting to PDF, then parsing with MinerU 2.0

        Note: This method requires LibreOffice to be installed separately for PDF conversion.
        MinerU 2.0 no longer includes built-in Office document conversion.

        Supported formats: .doc, .docx, .ppt, .pptx, .xls, .xlsx

        Args:
            doc_path: Path to the document file (.doc, .docx, .ppt, .pptx, .xls, .xlsx)
            output_dir: Output directory path
            lang: Document language for OCR optimization
            current_file: Current file path for progress tracking
            **kwargs: Additional parameters for mineru command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert Office document to PDF using base class method
            pdf_path = self.convert_office_to_pdf(doc_path, output_dir)

            # Parse the converted PDF
            return self.parse_pdf(
                pdf_path=pdf_path,
                output_dir=output_dir,
                method=method,
                lang=lang,
                current_file=current_file,
                **kwargs,
            )

        except Exception as e:
            self.logger.error(f"Error in parse_office_doc: {str(e)}")
            raise

    def parse_text_file(
        self,
        text_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse text file by first converting to PDF, then parsing with MinerU 2.0

        Supported formats: .txt, .md

        Args:
            text_path: Path to the text file (.txt, .md)
            output_dir: Output directory path
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for mineru command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert text file to PDF using base class method
            pdf_path = self.convert_text_to_pdf(text_path, output_dir)

            # Parse the converted PDF
            return self.parse_pdf(
                pdf_path=pdf_path, output_dir=output_dir, lang=lang, **kwargs
            )

        except Exception as e:
            self.logger.error(f"Error in parse_text_file: {str(e)}")
            raise

    def parse_document(
        self,
        file_path: Union[str, Path],
        method: str = "auto",
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse document using MinerU 2.0 based on file extension

        Args:
            file_path: Path to the file to be parsed
            method: Parsing method (auto, txt, ocr)
            output_dir: Output directory path
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for mineru command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        # Convert to Path object
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File does not exist: {file_path}")

        # Get file extension
        ext = file_path.suffix.lower()

        if ext in self.PLAIN_TEXT_FORMATS:
            return self.parse_plain_text(file_path)

        # Choose appropriate parser based on file type
        if ext == ".pdf":
            return self.parse_pdf(file_path, output_dir, method, lang, **kwargs)
        elif ext in self.IMAGE_FORMATS:
            return self.parse_image(file_path, output_dir, lang, **kwargs)
        elif ext in self.OFFICE_FORMATS:
            self.logger.warning(
                f"Warning: Office document detected ({ext}). "
                f"MinerU 2.0 requires conversion to PDF first."
            )
            return self.parse_office_doc(file_path, output_dir, lang, **kwargs)
        else:
            # For unsupported file types, try as PDF
            self.logger.warning(
                f"Warning: Unsupported file extension '{ext}', "
                f"attempting to parse as PDF"
            )
            return self.parse_pdf(file_path, output_dir, method, lang, **kwargs)

    def check_installation(self, api_url: str = None, **kwargs) -> bool:
        """
        Check if MinerU 2.0 is properly installed

        Args:
            api_url: If provided, remote API mode is assumed and CLI check is skipped
            **kwargs: Accepts mineru_api_url as alias for api_url (for HybridParser compat)

        Returns:
            bool: True if installation is valid (or remote API URL configured), False otherwise
        """
        # HybridParser passes mineru_api_url — treat as alias for api_url
        if not api_url:
            api_url = kwargs.get("mineru_api_url")
        if api_url:
            self.logger.debug("MinerU remote API mode — skipping CLI check")
            return True

        try:
            # Prepare subprocess parameters to hide console window on Windows
            import platform

            subprocess_kwargs = {
                "capture_output": True,
                "text": True,
                "check": True,
                "encoding": "utf-8",
                "errors": "ignore",
            }

            # Hide console window on Windows
            if platform.system() == "Windows":
                subprocess_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            MINERU_EXE = os.environ.get("KNG_MINERU_EXE", "mineru")
            result = subprocess.run([MINERU_EXE, "--version"], **subprocess_kwargs)
            self.logger.debug(f"MinerU version: {result.stdout.strip()}")
            return True
        except (subprocess.CalledProcessError, FileNotFoundError):
            self.logger.debug(
                "MinerU 2.0 is not properly installed. "
                "Please install it using: pip install -U 'mineru[core]'"
            )
            return False


class DoclingParser(Parser):
    """
    Docling document parsing utility class.

    Specialized in parsing Office documents and HTML files, converting the content
    into structured data and generating markdown and JSON output.
    """

    # Define Docling-specific formats
    HTML_FORMATS = {".html", ".htm", ".xhtml"}

    def __init__(self) -> None:
        """Initialize DoclingParser"""
        super().__init__()

    def parse_pdf(
        self,
        pdf_path: Union[str, Path],
        output_dir: Optional[str] = None,
        method: str = "auto",
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse PDF document using Docling

        Args:
            pdf_path: Path to the PDF file
            output_dir: Output directory path
            method: Parsing method (auto, txt, ocr)
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for docling command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert to Path object for easier handling
            pdf_path = Path(pdf_path)
            if not pdf_path.exists():
                raise FileNotFoundError(f"PDF file does not exist: {pdf_path}")

            name_without_suff = pdf_path.stem

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = pdf_path.parent / "docling_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)

            # Run docling command
            self._run_docling_command(
                input_path=pdf_path,
                output_dir=base_output_dir,
                file_stem=name_without_suff,
                **kwargs,
            )

            # Read the generated output files
            content_list, _ = self._read_output_files(
                base_output_dir, name_without_suff
            )
            return content_list

        except Exception as e:
            self.logger.error(f"Error in parse_pdf: {str(e)}")
            raise

    def parse_document(
        self,
        file_path: Union[str, Path],
        method: str = "auto",
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse document using Docling based on file extension

        Args:
            file_path: Path to the file to be parsed
            method: Parsing method
            output_dir: Output directory path
            lang: Document language for optimization
            **kwargs: Additional parameters for docling command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        # Convert to Path object
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File does not exist: {file_path}")

        # Get file extension
        ext = file_path.suffix.lower()

        if ext in self.PLAIN_TEXT_FORMATS:
            return self.parse_plain_text(file_path)

        # Choose appropriate parser based on file type
        if ext == ".pdf":
            return self.parse_pdf(
                file_path,
                output_dir,
                method,
                lang,
                **kwargs,
            )
        elif ext in self.OFFICE_FORMATS:
            return self.parse_office_doc(
                file_path,
                output_dir,
                lang,
                **kwargs,
            )
        elif ext in self.HTML_FORMATS:
            return self.parse_html(
                file_path,
                output_dir,
                lang,
                **kwargs,
            )
        else:
            raise ValueError(
                f"Unsupported file format: {ext}. "
                f"Docling only supports PDF files, Office formats ({', '.join(self.OFFICE_FORMATS)}) "
                f"and HTML formats ({', '.join(self.HTML_FORMATS)})"
            )

    def _run_docling_command(
        self,
        input_path: Union[str, Path],
        output_dir: Union[str, Path],
        file_stem: str,
        **kwargs,
    ) -> None:
        """
        Run docling command line tool or remote service

        Args:
            input_path: Path to input file or directory
            output_dir: Output directory path
            file_stem: File stem for creating subdirectory
            **kwargs: Additional parameters for docling command (e.g., docling_api_url)
        """
        # Check if remote Docling service should be used
        docling_api_url = kwargs.pop("docling_api_url", None)
        if docling_api_url:
            self._convert_via_service(input_path, output_dir, file_stem, docling_api_url)
            return

        # Local subprocess mode requires docling to be installed.
        try:
            import docling  # noqa: F401
        except ImportError:
            raise RuntimeError(
                "Docling is not installed. For local Docling parsing, "
                "install the 'local' dependency group (uv sync --group local). "
                "Alternatively, configure DOCLING_API_URL to use a remote Docling server."
            )

        # Create subdirectory structure similar to MinerU
        file_output_dir = Path(output_dir) / file_stem / "docling"
        file_output_dir.mkdir(parents=True, exist_ok=True)

        cmd_json = [
            "docling",
            "--output",
            str(file_output_dir),
            "--to",
            "json",
            str(input_path),
        ]
        cmd_md = [
            "docling",
            "--output",
            str(file_output_dir),
            "--to",
            "md",
            str(input_path),
        ]

        try:
            # Prepare subprocess parameters to hide console window on Windows
            import platform

            docling_subprocess_kwargs = {
                "capture_output": True,
                "text": True,
                "check": True,
                "encoding": "utf-8",
                "errors": "ignore",
            }

            # Hide console window on Windows
            if platform.system() == "Windows":
                docling_subprocess_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            result_json = subprocess.run(cmd_json, **docling_subprocess_kwargs)
            result_md = subprocess.run(cmd_md, **docling_subprocess_kwargs)
            self.logger.info("Docling command executed successfully")
            if result_json.stdout:
                self.logger.debug(f"JSON cmd output: {result_json.stdout}")
            if result_md.stdout:
                self.logger.debug(f"Markdown cmd output: {result_md.stdout}")
        except subprocess.CalledProcessError as e:
            self.logger.error(f"Error running docling command: {e}")
            if e.stderr:
                self.logger.error(f"Error details: {e.stderr}")
            raise
        except FileNotFoundError:
            raise RuntimeError(
                "docling command not found. Please ensure Docling is properly installed."
            )

    def _convert_via_service(
        self,
        input_path: Union[str, Path],
        output_dir: Union[str, Path],
        file_stem: str,
        api_url: str,
    ) -> None:
        """Convert document using a remote Docling service via httpx.

        Calls ``POST /v1/convert/file`` on the Docling API (synchronous mode).
        If the Docling server returns 504 (task exceeded ``max_sync_wait``) or
        404 (task result expired), falls back to the async pattern: resubmit via
        ``POST /v1/convert/file/async``, poll ``GET /v1/status/poll/{task_id}``,
        then fetch the result via ``GET /v1/result/{task_id}``.

        Tip: Increase ``DOCLING_SERVE_MAX_SYNC_WAIT`` on the Docling server to
        avoid the fallback for slow Office documents (default is 120s).
        """
        import httpx
        import time

        api_base = api_url.rstrip("/")
        input_path = Path(input_path)

        file_output_dir = Path(output_dir) / file_stem / "docling"
        file_output_dir.mkdir(parents=True, exist_ok=True)

        self.logger.info(f"Converting {input_path} via remote Docling service at {api_url}")

        # Try synchronous endpoint first
        sync_url = f"{api_base}/v1/convert/file"
        result = None

        try:
            with open(input_path, "rb") as f:
                files = {"files": (input_path.name, f)}
                data = {
                    "to_formats": ["md", "json"],
                    "image_export_mode": "placeholder",
                    "abort_on_error": "true",
                }
                response = httpx.post(
                    sync_url,
                    files=files,
                    data=data,
                    timeout=httpx.Timeout(600.0, connect=30.0),
                )
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as e:
            status_code = e.response.status_code
            if status_code in (404, 504):
                self.logger.warning(
                    f"Docling sync endpoint returned HTTP {status_code}, "
                    f"falling back to async mode"
                )
            else:
                raise RuntimeError(
                    f"Docling API returned HTTP {status_code}: {e.response.text[:500]}"
                ) from e
        except httpx.ConnectError as e:
            raise RuntimeError(
                f"Cannot connect to Docling API at {api_url}: {e}"
            ) from e
        except httpx.TimeoutException as e:
            self.logger.warning(
                f"Docling sync request timed out for {input_path.name}, "
                f"falling back to async mode"
            )

        # Fallback: async submit + poll + fetch result
        if result is None:
            result = self._convert_via_service_async(input_path, api_base)

        # Check Docling business status (HTTP 200 doesn't mean success)
        docling_status = result.get("status", "")
        docling_errors = result.get("errors", [])
        if docling_status in ("failure", "skipped") or docling_errors:
            error_msgs = "; ".join(
                e.get("error_message", str(e)) for e in docling_errors
            ) if docling_errors else f"Docling returned status: {docling_status}"
            raise RuntimeError(
                f"Docling conversion failed for {input_path.name}: {error_msgs}"
            )

        doc = result.get("document", {})

        # Save JSON content (DoclingDocument dict)
        json_content = doc.get("json_content")
        if json_content:
            json_file = file_output_dir / f"{file_stem}.json"
            if isinstance(json_content, str):
                try:
                    json_data = json.loads(json_content)
                except json.JSONDecodeError:
                    json_data = json_content
            else:
                json_data = json_content
            json_file.write_text(
                json.dumps(json_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        # Save markdown content
        md_content = doc.get("md_content")
        if md_content:
            md_file = file_output_dir / f"{file_stem}.md"
            md_file.write_text(md_content, encoding="utf-8")

        self.logger.info(f"Remote Docling conversion complete, saved to {file_output_dir}")

    def _convert_via_service_async(
        self,
        input_path: Union[str, Path],
        api_base: str,
    ) -> dict:
        """Fallback: submit via async endpoint, poll, then fetch result."""
        import httpx
        import time

        # Step 1: Submit async conversion task
        async_url = f"{api_base}/v1/convert/file/async"
        try:
            with open(input_path, "rb") as f:
                files = {"files": (input_path.name, f)}
                data = {
                    "to_formats": ["md", "json"],
                    "image_export_mode": "placeholder",
                    "abort_on_error": "true",
                }
                submit_resp = httpx.post(
                    async_url,
                    files=files,
                    data=data,
                    timeout=httpx.Timeout(60.0, connect=30.0),
                )
            submit_resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise RuntimeError(
                f"Docling async API returned HTTP {e.response.status_code}: {e.response.text[:500]}"
            ) from e
        except httpx.ConnectError as e:
            raise RuntimeError(f"Cannot connect to Docling API: {e}") from e
        except httpx.TimeoutException as e:
            raise RuntimeError(f"Docling async submit timed out: {e}") from e

        submit_data = submit_resp.json()
        task_id = submit_data.get("task_id")
        if not task_id:
            raise RuntimeError(f"Docling async submit did not return task_id: {submit_data}")

        self.logger.info(f"Docling async task submitted, task_id={task_id}")

        # Step 2: Poll task status until completion
        poll_url = f"{api_base}/v1/status/poll/{task_id}"
        poll_interval = 2.0
        max_wait = 600.0
        start_time = time.monotonic()

        while True:
            elapsed = time.monotonic() - start_time
            if elapsed > max_wait:
                raise RuntimeError(
                    f"Docling task {task_id} did not complete within {max_wait}s"
                )

            try:
                poll_resp = httpx.get(
                    poll_url,
                    params={"wait": poll_interval},
                    timeout=httpx.Timeout(poll_interval + 10.0, connect=10.0),
                )
                poll_resp.raise_for_status()
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    raise RuntimeError(f"Docling task {task_id} not found") from e
                self.logger.warning(f"Docling poll HTTP {e.response.status_code}, retrying...")
                time.sleep(poll_interval)
                continue
            except (httpx.ConnectError, httpx.TimeoutException):
                time.sleep(poll_interval)
                continue

            poll_data = poll_resp.json()
            task_status = poll_data.get("task_status", "").lower()

            if task_status in ("success", "completed"):
                break
            elif task_status in ("failure", "error"):
                error_msg = poll_data.get("error_message") or poll_data.get("message") or str(poll_data)
                raise RuntimeError(f"Docling task {task_id} failed: {error_msg}")

        self.logger.info(f"Docling async task {task_id} completed, fetching result")

        # Step 3: Fetch the conversion result
        result_url = f"{api_base}/v1/result/{task_id}"
        try:
            result_resp = httpx.get(result_url, timeout=httpx.Timeout(60.0, connect=10.0))
            result_resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise RuntimeError(
                f"Docling result API returned HTTP {e.response.status_code}: {e.response.text[:500]}"
            ) from e

        result = result_resp.json()
        # Check Docling business status
        docling_status = result.get("status", "")
        docling_errors = result.get("errors", [])
        if docling_status in ("failure", "skipped") or docling_errors:
            error_msgs = "; ".join(
                e.get("error_message", str(e)) for e in docling_errors
            ) if docling_errors else f"Docling returned status: {docling_status}"
            raise RuntimeError(
                f"Docling async conversion failed: {error_msgs}"
            )
        return result

    def _read_output_files(
        self,
        output_dir: Path,
        file_stem: str,
    ) -> Tuple[List[Dict[str, Any]], str]:
        """
        Read the output files generated by docling and convert to MinerU format

        Args:
            output_dir: Output directory
            file_stem: File name without extension

        Returns:
            Tuple containing (content list JSON, Markdown text)
        """
        # Use subdirectory structure similar to MinerU
        file_subdir = output_dir / file_stem / "docling"
        md_file = file_subdir / f"{file_stem}.md"
        json_file = file_subdir / f"{file_stem}.json"

        # Read markdown content
        md_content = ""
        if md_file.exists():
            try:
                with open(md_file, "r", encoding="utf-8") as f:
                    md_content = f.read()
            except Exception as e:
                self.logger.warning(f"Could not read markdown file {md_file}: {e}")

        # Read JSON content and convert format
        content_list = []
        if json_file.exists():
            try:
                with open(json_file, "r", encoding="utf-8") as f:
                    docling_content = json.load(f)
                    # Convert docling format to minerU format
                    content_list = self.read_from_block_recursive(
                        docling_content["body"],
                        "body",
                        file_subdir,
                        0,
                        "0",
                        docling_content,
                    )
            except Exception as e:
                self.logger.warning(
                    f"Could not read or convert JSON file {json_file}: {e}"
                )
        return content_list, md_content

    def read_from_block_recursive(
        self,
        block,
        type: str,
        output_dir: Path,
        cnt: int,
        num: str,
        docling_content: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        content_list = []
        if not block.get("children"):
            cnt += 1
            content_list.append(self.read_from_block(block, type, output_dir, cnt, num))
        else:
            if type not in ["groups", "body"]:
                cnt += 1
                content_list.append(
                    self.read_from_block(block, type, output_dir, cnt, num)
                )
            members = block["children"]
            for member in members:
                cnt += 1
                member_tag = member["$ref"]
                member_type = member_tag.split("/")[1]
                member_num = member_tag.split("/")[2]
                member_block = docling_content[member_type][int(member_num)]
                content_list.extend(
                    self.read_from_block_recursive(
                        member_block,
                        member_type,
                        output_dir,
                        cnt,
                        member_num,
                        docling_content,
                    )
                )
        return content_list

    def read_from_block(
        self, block, type: str, output_dir: Path, cnt: int, num: str
    ) -> Dict[str, Any]:
        page_idx = cnt // 10
        provenance = block.get("prov") or []
        if provenance and isinstance(provenance[0], dict):
            page_no = provenance[0].get("page_no")
            if isinstance(page_no, int):
                page_idx = max(0, page_no - 1)

        if type == "texts":
            if block["label"] == "formula":
                return {
                    "type": "equation",
                    "img_path": "",
                    "text": block["orig"],
                    "text_format": "unknown",
                    "page_idx": page_idx,
                }
            else:
                text_item = {
                    "type": "text",
                    "text": block["orig"],
                    "page_idx": page_idx,
                    "label": block.get("label", "text"),
                }
                heading_level = block.get("level", block.get("heading_level"))
                if heading_level is not None:
                    text_item["heading_level"] = heading_level
                return text_item
        elif type == "pictures":
            try:
                base64_uri = block["image"]["uri"]
                base64_str = base64_uri.split(",")[1]
                # Create images directory within the docling subdirectory
                image_dir = output_dir / "images"
                image_dir.mkdir(parents=True, exist_ok=True)  # Ensure directory exists
                image_path = image_dir / f"image_{num}.png"
                with open(image_path, "wb") as f:
                    f.write(base64.b64decode(base64_str))
                return {
                    "type": "image",
                    "img_path": str(image_path.resolve()),  # Convert to absolute path
                    "image_caption": block.get("caption", ""),
                    "image_footnote": block.get("footnote", ""),
                    "page_idx": cnt // 10,
                }
            except Exception as e:
                self.logger.warning(f"Failed to process image {num}: {e}")
                return {
                    "type": "text",
                    "text": f"[Image processing failed: {block.get('caption', '')}]",
                    "page_idx": cnt // 10,
                }
        else:
            try:
                return {
                    "type": "table",
                    "img_path": "",
                    "table_caption": block.get("caption", ""),
                    "table_footnote": block.get("footnote", ""),
                    "table_body": block.get("data", []),
                    "page_idx": cnt // 10,
                }
            except Exception as e:
                self.logger.warning(f"Failed to process table {num}: {e}")
                return {
                    "type": "text",
                    "text": f"[Table processing failed: {block.get('caption', '')}]",
                    "page_idx": cnt // 10,
                }

    def _parse_office_doc_fallback(
        self,
        doc_path: Path,
    ) -> List[Dict[str, Any]]:
        """
        轻量级 fallback：使用 python-docx 和 olefile 提取 doc/docx 文本
        
        当 docling 不可用时调用此方法。
        
        Args:
            doc_path: 文档路径
            
        Returns:
            List[Dict[str, Any]]: 内容块列表
        """
        ext = doc_path.suffix.lower()
        text_content = ""
        
        try:
            if ext == ".docx":
                # 使用 python-docx 解析 docx
                from docx import Document
                doc = Document(str(doc_path))
                paragraphs = []
                for para in doc.paragraphs:
                    if para.text.strip():
                        paragraphs.append(para.text)
                text_content = "\n\n".join(paragraphs)
                self.logger.info(f"Extracted {len(paragraphs)} paragraphs from {doc_path.name} using python-docx")
                
            elif ext == ".doc":
                # 使用 olefile 解析 doc
                import olefile
                ole = olefile.OleFileIO(str(doc_path))
                
                # 尝试读取 WordDocument stream
                if ole.exists("WordDocument"):
                    # 读取文本流
                    word_stream = ole.openstream("WordDocument").read()
                    # 尝试多种编码提取文本
                    for encoding in ["utf-16-le", "gbk", "gb2312", "utf-8"]:
                        try:
                            text = word_stream.decode(encoding, errors="ignore")
                            # 清理非打印字符
                            text = "".join(c for c in text if c.isprintable() or c in "\n\r\t")
                            if len(text) > 100:  # 至少要有 100 个字符
                                text_content = text
                                self.logger.info(f"Extracted text from {doc_path.name} using olefile with {encoding}")
                                break
                        except Exception as e:
                            self.logger.debug(f"Failed to decode with {encoding}: {e}")
                
                ole.close()
                
            else:
                # ppt/xls 等格式暂不支持 fallback
                raise ValueError(f"Fallback parser does not support {ext} format")
                
        except ImportError as e:
            raise RuntimeError(f"Required library not installed: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to parse {doc_path.name} with fallback parser: {e}")
        
        if not text_content.strip():
            raise ValueError(f"No text content extracted from {doc_path.name}")
        
        # 返回符合 MinerU 格式的 content_list
        return [
            {
                "type": "text",
                "text": text_content,
            }
        ]

    def parse_office_doc(
        self,
        doc_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse office document using Docling, with fallback to python-docx/olefile

        Supported formats: .doc, .docx, .ppt, .pptx, .xls, .xlsx

        Args:
            doc_path: Path to the document file
            output_dir: Output directory path
            lang: Document language for optimization
            **kwargs: Additional parameters for docling command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert to Path object
            doc_path = Path(doc_path)
            if not doc_path.exists():
                raise FileNotFoundError(f"Document file does not exist: {doc_path}")

            if doc_path.suffix.lower() not in self.OFFICE_FORMATS:
                raise ValueError(f"Unsupported office format: {doc_path.suffix}")

            name_without_suff = doc_path.stem

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = doc_path.parent / "docling_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)

            # 尝试使用 docling 解析
            try:
                # Run docling command
                self._run_docling_command(
                    input_path=doc_path,
                    output_dir=base_output_dir,
                    file_stem=name_without_suff,
                    **kwargs,
                )

                # Read the generated output files
                content_list, _ = self._read_output_files(
                    base_output_dir, name_without_suff
                )
                
                # 如果 docling 成功提取内容，返回结果
                if content_list:
                    return content_list
                    
            except (RuntimeError, ImportError) as e:
                # docling 不可用，尝试 fallback
                self.logger.warning(f"Docling not available: {e}. Trying fallback parser...")
                
                # 只对 doc/docx 使用 fallback
                if doc_path.suffix.lower() in [".doc", ".docx"]:
                    try:
                        fallback_content = self._parse_office_doc_fallback(doc_path)
                        if fallback_content:
                            self.logger.info(f"Successfully parsed {doc_path.name} using fallback parser")
                            return fallback_content
                    except Exception as fallback_error:
                        self.logger.error(f"Fallback parser also failed: {fallback_error}")
                        raise fallback_error
                else:
                    # ppt/xls 等格式没有 fallback，抛出原始错误
                    raise e

            # 如果 docling 和 fallback 都没有返回内容
            raise ValueError(f"No content extracted from {doc_path.name}")

        except Exception as e:
            self.logger.error(f"Error in parse_office_doc: {str(e)}")
            raise

    def parse_html(
        self,
        html_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """
        Parse HTML document using Docling

        Supported formats: .html, .htm, .xhtml

        Args:
            html_path: Path to the HTML file
            output_dir: Output directory path
            lang: Document language for optimization
            **kwargs: Additional parameters for docling command

        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        try:
            # Convert to Path object
            html_path = Path(html_path)
            if not html_path.exists():
                raise FileNotFoundError(f"HTML file does not exist: {html_path}")

            if html_path.suffix.lower() not in self.HTML_FORMATS:
                raise ValueError(f"Unsupported HTML format: {html_path.suffix}")

            name_without_suff = html_path.stem

            # Prepare output directory
            if output_dir:
                base_output_dir = Path(output_dir)
            else:
                base_output_dir = html_path.parent / "docling_output"

            base_output_dir.mkdir(parents=True, exist_ok=True)

            # Run docling command
            self._run_docling_command(
                input_path=html_path,
                output_dir=base_output_dir,
                file_stem=name_without_suff,
                **kwargs,
            )

            # Read the generated output files
            content_list, _ = self._read_output_files(
                base_output_dir, name_without_suff
            )
            return content_list

        except Exception as e:
            self.logger.error(f"Error in parse_html: {str(e)}")
            raise

    def check_installation(self, api_url: str = None, **kwargs) -> bool:
        """
        Check if Docling is properly installed

        Args:
            api_url: If provided, remote API mode is assumed and CLI check is skipped
            **kwargs: Accepts docling_api_url as alias for api_url (for HybridParser compat)

        Returns:
            bool: True if installation is valid (or remote API URL configured), False otherwise
        """
        # HybridParser passes docling_api_url — treat as alias for api_url
        if not api_url:
            api_url = kwargs.get("docling_api_url")
        if api_url:
            self.logger.debug("Docling remote API mode — skipping CLI check")
            return True

        try:
            # Prepare subprocess parameters to hide console window on Windows
            import platform

            subprocess_kwargs = {
                "capture_output": True,
                "text": True,
                "check": True,
                "encoding": "utf-8",
                "errors": "ignore",
            }

            # Hide console window on Windows
            if platform.system() == "Windows":
                subprocess_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            result = subprocess.run(["docling", "--version"], **subprocess_kwargs)
            self.logger.debug(f"Docling version: {result.stdout.strip()}")
            return True
        except (subprocess.CalledProcessError, FileNotFoundError):
            self.logger.debug(
                "Docling is not properly installed. "
                "Please ensure it is installed correctly."
            )
            return False


def main():
    """
    Main function to run the document parser from command line
    """
    parser = argparse.ArgumentParser(
        description="Parse documents using MinerU 2.0 or Docling"
    )
    parser.add_argument("file_path", help="Path to the document to parse")
    parser.add_argument("--output", "-o", help="Output directory path")
    parser.add_argument(
        "--method",
        "-m",
        choices=["auto", "txt", "ocr"],
        default="auto",
        help="Parsing method (auto, txt, ocr)",
    )
    parser.add_argument(
        "--lang",
        "-l",
        help="Document language for OCR optimization (e.g., ch, en, ja)",
    )
    parser.add_argument(
        "--backend",
        "-b",
        choices=[
            "pipeline",
            "vlm-transformers",
            "vlm-sglang-engine",
            "vlm-sglang-client",
        ],
        default="pipeline",
        help="Parsing backend",
    )
    parser.add_argument(
        "--device",
        "-d",
        help="Inference device (e.g., cpu, cuda, cuda:0, npu, mps)",
    )
    parser.add_argument(
        "--source",
        choices=["huggingface", "modelscope", "local"],
        default="huggingface",
        help="Model source",
    )
    parser.add_argument(
        "--no-formula",
        action="store_true",
        help="Disable formula parsing",
    )
    parser.add_argument(
        "--no-table",
        action="store_true",
        help="Disable table parsing",
    )
    parser.add_argument(
        "--stats", action="store_true", help="Display content statistics"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check parser installation",
    )
    parser.add_argument(
        "--parser",
        choices=["mineru", "docling"],
        default="mineru",
        help="Parser selection",
    )
    parser.add_argument(
        "--vlm_url",
        help="When the backend is `vlm-sglang-client`, you need to specify the server_url, for example:`http://127.0.0.1:30000`",
    )

    args = parser.parse_args()

    # Check installation if requested
    if args.check:
        doc_parser = DoclingParser() if args.parser == "docling" else MineruParser()
        if doc_parser.check_installation():
            print(f"✅ {args.parser.title()} is properly installed")
            return 0
        else:
            print(f"❌ {args.parser.title()} installation check failed")
            return 1

    try:
        # Parse the document
        doc_parser = DoclingParser() if args.parser == "docling" else MineruParser()
        content_list = doc_parser.parse_document(
            file_path=args.file_path,
            method=args.method,
            output_dir=args.output,
            lang=args.lang,
            backend=args.backend,
            device=args.device,
            source=args.source,
            formula=not args.no_formula,
            table=not args.no_table,
            vlm_url=args.vlm_url,
        )

        print(f"✅ Successfully parsed: {args.file_path}")
        print(f"📊 Extracted {len(content_list)} content blocks")

        # Display statistics if requested
        if args.stats:
            print("\n📈 Document Statistics:")
            print(f"Total content blocks: {len(content_list)}")

            # Count different types of content
            content_types = {}
            for item in content_list:
                if isinstance(item, dict):
                    content_type = item.get("type", "unknown")
                    content_types[content_type] = content_types.get(content_type, 0) + 1

            if content_types:
                print("\n📋 Content Type Distribution:")
                for content_type, count in sorted(content_types.items()):
                    print(f"  • {content_type}: {count}")

    except Exception as e:
        print(f"❌ Error: {str(e)}")
        return 1

    return 0


class HybridParser(Parser):
    """
    Hybrid parser that uses Docling for HTML/text-only Office files and MinerU
    for other formats.

    - DOCX: Docling for text-only files; MinerU OCR for visual/empty files
    - Docling: .html, .htm, .doc, .ppt, .pptx, .xls, .xlsx
    - MinerU: .pdf, images, .txt, .md, and other formats
    """

    # Docling-specific formats
    DOCLING_FORMATS = {".html", ".htm"} | Parser.OFFICE_FORMATS

    def __init__(self):
        """Initialize HybridParser"""
        super().__init__()
        self._mineru_parser = None
        self._docling_parser = None

    @property
    def mineru_parser(self):
        if self._mineru_parser is None:
            from raganything.parser import MineruParser
            self._mineru_parser = MineruParser()
        return self._mineru_parser

    @property
    def docling_parser(self):
        if self._docling_parser is None:
            from raganything.parser import DoclingParser
            self._docling_parser = DoclingParser()
        return self._docling_parser

    def _get_parser_for_file(self, file_path: Union[str, Path]) -> Union["MineruParser", "DoclingParser"]:
        """Get the appropriate parser for the given file"""
        file_path = Path(file_path)
        ext = file_path.suffix.lower()

        if ext in self.DOCLING_FORMATS:
            return self.docling_parser
        else:
            return self.mineru_parser

    @classmethod
    def inspect_docx_content(cls, doc_path: Union[str, Path]) -> Tuple[bool, bool]:
        """Return whether a DOCX contains visible text and visual content.

        DOCX is an OOXML zip archive.  Inspecting it before parsing lets the
        hybrid parser reserve Docling for text-only Word documents and route
        screenshots, drawings, and otherwise empty documents through
        LibreOffice + MinerU OCR.

        If the archive cannot be inspected, the exception is allowed to
        propagate so the caller can choose the safer OCR route.
        """
        doc_path = Path(doc_path)
        if doc_path.suffix.lower() != ".docx":
            raise ValueError(f"Not a DOCX file: {doc_path}")

        has_text = False
        has_visual_content = False

        with zipfile.ZipFile(doc_path) as archive:
            member_names = archive.namelist()
            if any(
                name.lower().startswith("word/media/") and not name.endswith("/")
                for name in member_names
            ):
                has_visual_content = True

            # A relationship of type ``image`` also covers externally linked
            # pictures that do not have a payload under ``word/media``.
            for member_name in member_names:
                normalized_name = member_name.lower()
                if not (
                    normalized_name.startswith("word/")
                    and normalized_name.endswith(".rels")
                ):
                    continue
                try:
                    root = ElementTree.fromstring(archive.read(member_name))
                except ElementTree.ParseError:
                    continue
                if any(
                    relationship.attrib.get("Type", "")
                    .lower()
                    .rstrip("/")
                    .endswith("/image")
                    for relationship in root
                ):
                    has_visual_content = True
                    break

            for member_name in member_names:
                normalized_name = member_name.lower()
                if not (
                    normalized_name.startswith("word/")
                    and normalized_name.endswith(".xml")
                ):
                    continue

                try:
                    root = ElementTree.fromstring(archive.read(member_name))
                except ElementTree.ParseError:
                    cls.logger.warning(
                        "Could not inspect DOCX XML member %s in %s",
                        member_name,
                        doc_path,
                    )
                    continue

                for element in root.iter():
                    local_name = element.tag.rsplit("}", 1)[-1]
                    if local_name == "t" and (element.text or "").strip():
                        has_text = True
                    if has_text and has_visual_content:
                        return True, True

        return has_text, has_visual_content

    @staticmethod
    def _has_meaningful_text(content_list: List[Dict[str, Any]]) -> bool:
        """Return True when parser output contains non-blank textual content."""
        for item in content_list or []:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                return True
        return False

    def _parse_docx_with_mineru_ocr(
        self,
        doc_path: Union[str, Path],
        output_dir: Optional[str],
        lang: Optional[str],
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """Convert a DOCX to PDF and parse the result with MinerU OCR."""
        mineru_kwargs = {
            key: value
            for key, value in kwargs.items()
            if key not in ("docling_api_url", "mineru_api_url")
        }
        if "api_url" not in mineru_kwargs and kwargs.get("mineru_api_url"):
            mineru_kwargs["api_url"] = kwargs["mineru_api_url"]
        mineru_kwargs["current_file"] = str(doc_path)

        self.logger.info(
            "Routing DOCX through LibreOffice + MinerU OCR: %s", doc_path
        )
        return self.mineru_parser.parse_office_doc(
            doc_path=doc_path,
            output_dir=output_dir,
            lang=lang,
            method="ocr",
            **mineru_kwargs,
        )
    
    def parse_document(
        self,
        file_path: Union[str, Path],
        method: str = "auto",
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs
    ) -> List[Dict[str, Any]]:
        """
        Parse a document using the appropriate parser based on file type.
        
        Args:
            file_path: Path to the file to be parsed
            method: Parsing method (auto, txt, ocr)
            output_dir: Output directory path
            lang: Document language for OCR optimization
            **kwargs: Additional parameters for parser-specific command
            
        Returns:
            List[Dict[str, Any]]: List of content blocks
        """
        parser = self._get_parser_for_file(file_path)
        ext = Path(file_path).suffix.lower()

        if ext in self.PLAIN_TEXT_FORMATS:
            return self.parse_plain_text(Path(file_path))

        if ext == ".docx":
            return self.parse_office_doc(
                doc_path=file_path,
                output_dir=output_dir,
                lang=lang,
                **kwargs,
            )

        self.logger.info(f"Using {'Docling' if ext in self.DOCLING_FORMATS else 'MinerU'} for {ext} file: {file_path}")
        
        # Pass current_file only to MinerU parser for progress tracking
        if ext not in self.DOCLING_FORMATS:
            kwargs['current_file'] = str(file_path)
            kwargs = {k: v for k, v in kwargs.items() if k not in ('docling_api_url',)}
        else:
            kwargs = {k: v for k, v in kwargs.items() if k not in ('mineru_api_url',)}
        
        return parser.parse_document(
            file_path=file_path,
            method=method,
            output_dir=output_dir,
            lang=lang,
            **kwargs
        )
    
    def parse_pdf(
        self,
        pdf_path: Union[str, Path],
        output_dir: Optional[str] = None,
        method: str = "auto",
        lang: Optional[str] = None,
        **kwargs
    ) -> List[Dict[str, Any]]:
        """Parse PDF using MinerU"""
        kwargs['current_file'] = str(pdf_path)
        mineru_kwargs = {k: v for k, v in kwargs.items() if k not in ('docling_api_url',)}
        return self.mineru_parser.parse_pdf(
            pdf_path=pdf_path,
            output_dir=output_dir,
            method=method,
            lang=lang,
            **mineru_kwargs
        )
    
    def parse_image(
        self,
        image_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs
    ) -> List[Dict[str, Any]]:
        """Convert an image to a retained PDF and parse it with MinerU OCR."""
        image_path = Path(image_path)
        if not image_path.exists():
            raise FileNotFoundError(f"Image file does not exist: {image_path}")
        if image_path.suffix.lower() not in self.IMAGE_FORMATS:
            raise ValueError(
                f"Unsupported image format for Hybrid parsing: {image_path.suffix}"
            )

        base_output_dir = (
            Path(output_dir)
            if output_dir
            else image_path.parent / "mineru_output"
        )
        base_output_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = base_output_dir / f"{image_path.stem}.pdf"
        temporary_pdf_path: Path | None = None
        converted_frames = []

        try:
            from PIL import Image, ImageOps, ImageSequence

            file_descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{image_path.stem}-image-to-pdf-",
                suffix=".pdf",
                dir=base_output_dir,
            )
            os.close(file_descriptor)
            temporary_pdf_path = Path(temporary_name)

            with Image.open(image_path) as source_image:
                for frame_index, source_frame in enumerate(
                    ImageSequence.Iterator(source_image)
                ):
                    try:
                        oriented_frame = ImageOps.exif_transpose(source_frame)
                        rgba_frame = oriented_frame.convert("RGBA")
                        rgb_frame = Image.new(
                            "RGB", rgba_frame.size, (255, 255, 255)
                        )
                        rgb_frame.paste(rgba_frame, mask=rgba_frame.getchannel("A"))
                        converted_frames.append(rgb_frame)
                        rgba_frame.close()
                        if oriented_frame is not source_frame:
                            oriented_frame.close()
                    except Exception as exc:
                        raise RuntimeError(
                            f"Failed to convert frame {frame_index} of "
                            f"image {image_path.name}: {exc}"
                        ) from exc

            if not converted_frames:
                raise RuntimeError(f"Image {image_path.name} contains no frames")

            converted_frames[0].save(
                temporary_pdf_path,
                format="PDF",
                save_all=True,
                append_images=converted_frames[1:],
            )
            if temporary_pdf_path.stat().st_size < 100:
                raise RuntimeError(
                    f"Generated PDF for image {image_path.name} is empty or corrupted"
                )
            os.replace(temporary_pdf_path, pdf_path)
            temporary_pdf_path = None
        except Exception as exc:
            if temporary_pdf_path is not None and temporary_pdf_path.exists():
                temporary_pdf_path.unlink()
            if isinstance(exc, RuntimeError) and image_path.name in str(exc):
                raise
            raise RuntimeError(
                f"Failed to convert image {image_path.name} to PDF: {exc}"
            ) from exc
        finally:
            for frame in converted_frames:
                frame.close()

        mineru_kwargs = {
            key: value
            for key, value in kwargs.items()
            if key not in ("docling_api_url", "mineru_api_url", "current_file")
        }
        if "api_url" not in mineru_kwargs and kwargs.get("mineru_api_url"):
            mineru_kwargs["api_url"] = kwargs["mineru_api_url"]
        mineru_kwargs["current_file"] = str(image_path)

        self.logger.info(
            "Routing image through retained PDF + MinerU OCR: %s -> %s",
            image_path,
            pdf_path,
        )
        content_list = self.mineru_parser.parse_pdf(
            pdf_path=pdf_path,
            output_dir=str(base_output_dir),
            method="ocr",
            lang=lang,
            **mineru_kwargs
        )
        return self._normalize_image_ocr_content(content_list)

    @staticmethod
    def _html_to_plain_text(value: str) -> str:
        """Convert MinerU table HTML to readable text without using a VLM."""
        import html
        import re

        text = re.sub(r"</(?:td|th)\s*>", "\t", value, flags=re.IGNORECASE)
        text = re.sub(r"</tr\s*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        lines = [" ".join(line.split()) for line in html.unescape(text).splitlines()]
        return "\n".join(line for line in lines if line).strip()

    @classmethod
    def _normalize_image_ocr_content(
        cls, content_list: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Keep only OCR text from standalone images.

        Image blocks are deliberately discarded so Hybrid image ingestion never
        invokes multimodal/VLM processing. MinerU table HTML is flattened into
        ordinary text and inserted through the normal text pipeline.
        """
        text_blocks: List[Dict[str, Any]] = []
        for item in content_list or []:
            if not isinstance(item, dict):
                continue

            raw_text = item.get("text")
            if isinstance(raw_text, str) and raw_text.strip():
                text = raw_text.strip()
            else:
                table_body = item.get("table_body")
                html_body = item.get("html")
                if isinstance(table_body, str) and table_body.strip():
                    text = cls._html_to_plain_text(table_body)
                elif isinstance(html_body, str) and html_body.strip():
                    text = cls._html_to_plain_text(html_body)
                else:
                    continue

            if text:
                text_blocks.append(
                    {
                        "type": "text",
                        "text": text,
                        "page_idx": item.get("page_idx", 0),
                    }
                )

        return text_blocks
    
    def parse_office_doc(
        self,
        doc_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs
    ) -> List[Dict[str, Any]]:
        """Parse Office documents, routing non-text-only DOCX files to OCR.

        Text-only DOCX files use Docling.  DOCX files containing images or
        drawings, and DOCX files containing no visible text, are converted to
        PDF and parsed with MinerU OCR.  Other Office formats keep the existing
        Docling behavior.
        """
        doc_path = Path(doc_path)
        if doc_path.suffix.lower() != ".docx":
            docling_kwargs = {
                key: value
                for key, value in kwargs.items()
                if key not in ("api_url", "mineru_api_url")
            }
            return self.docling_parser.parse_office_doc(
                doc_path=doc_path,
                output_dir=output_dir,
                lang=lang,
                **docling_kwargs,
            )

        try:
            has_text, has_visual_content = self.inspect_docx_content(doc_path)
            self.logger.info(
                "DOCX content inspection for %s: has_text=%s, has_visual_content=%s",
                doc_path,
                has_text,
                has_visual_content,
            )
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            self.logger.warning(
                "Could not reliably inspect DOCX %s (%s); using MinerU OCR",
                doc_path,
                exc,
            )
            return self._parse_docx_with_mineru_ocr(
                doc_path, output_dir, lang, **kwargs
            )

        if has_visual_content or not has_text:
            return self._parse_docx_with_mineru_ocr(
                doc_path, output_dir, lang, **kwargs
            )

        docling_kwargs = {
            key: value
            for key, value in kwargs.items()
            if key not in ("api_url", "mineru_api_url")
        }
        try:
            content_list = self.docling_parser.parse_office_doc(
                doc_path=doc_path,
                output_dir=output_dir,
                lang=lang,
                **docling_kwargs,
            )
        except Exception as exc:
            self.logger.warning(
                "Docling failed for text-only DOCX %s (%s); falling back to MinerU OCR",
                doc_path,
                exc,
            )
            return self._parse_docx_with_mineru_ocr(
                doc_path, output_dir, lang, **kwargs
            )

        if not self._has_meaningful_text(content_list):
            self.logger.warning(
                "Docling returned no meaningful text for %s; falling back to MinerU OCR",
                doc_path,
            )
            return self._parse_docx_with_mineru_ocr(
                doc_path, output_dir, lang, **kwargs
            )
        return content_list
    
    def parse_html(
        self,
        html_path: Union[str, Path],
        output_dir: Optional[str] = None,
        lang: Optional[str] = None,
        **kwargs
    ) -> List[Dict[str, Any]]:
        """Parse HTML document using Docling"""
        return self.docling_parser.parse_html(
            html_path=html_path,
            output_dir=output_dir,
            lang=lang,
            **kwargs
        )
    
    def check_installation(self, mineru_api_url: str = None, docling_api_url: str = None) -> bool:
        """Check if both parsers are properly installed

        Args:
            mineru_api_url: If provided, MinerU remote API mode is assumed
            docling_api_url: If provided, Docling remote API mode is assumed

        Returns:
            bool: True if all needed parsers are available (local or remote)
        """
        mineru_ok = False
        docling_ok = False
        try:
            mineru_ok = self.mineru_parser.check_installation(api_url=mineru_api_url)
        except Exception:
            pass
        try:
            docling_ok = self.docling_parser.check_installation(api_url=docling_api_url)
        except Exception:
            pass
        if not mineru_ok or not docling_ok:
            self.logger.warning(
                f"HybridParser: mineru installed={mineru_ok}, docling installed={docling_ok}. "
                f"Install the 'local' dependency group (uv sync --group local) for full functionality."
            )
        return mineru_ok and docling_ok


if __name__ == "__main__":
    exit(main())

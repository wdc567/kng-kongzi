import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from raganything.parser import HybridParser, MineruParser


WORD_NAMESPACE = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DRAWING_NAMESPACE = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"


def _write_docx(
    path: Path,
    text: str = "",
    include_image: bool = False,
    include_drawing: bool = False,
) -> None:
    text_xml = f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" if text else ""
    drawing_xml = (
        "<w:drawing><wp:inline /></w:drawing>"
        if include_image or include_drawing
        else ""
    )
    document_xml = (
        f'<w:document xmlns:w="{WORD_NAMESPACE}" xmlns:wp="{DRAWING_NAMESPACE}">'
        f"<w:body>{text_xml}{drawing_xml}</w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
        if include_image:
            archive.writestr("word/media/image1.png", b"image bytes")


class _FakeDoclingParser:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def parse_office_doc(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


class _FakeMineruParser:
    def __init__(self, result=None):
        self.result = result or [{"type": "text", "text": "OCR text"}]
        self.calls = []

    def parse_office_doc(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class HybridDocxRoutingTests(unittest.TestCase):
    def _parser(self, docling_result=None, docling_error=None):
        parser = HybridParser()
        parser._docling_parser = _FakeDoclingParser(docling_result, docling_error)
        parser._mineru_parser = _FakeMineruParser()
        return parser

    def test_docx_with_text_and_image_uses_mineru_ocr(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "mixed.docx"
            _write_docx(docx_path, text="正文", include_image=True)
            parser = self._parser(docling_result=[{"type": "text", "text": "正文"}])

            result = parser.parse_office_doc(
                docx_path,
                mineru_api_url="http://mineru",
                docling_api_url="http://docling",
            )

            self.assertEqual(result[0]["text"], "OCR text")
            self.assertEqual(parser._docling_parser.calls, [])
            self.assertEqual(len(parser._mineru_parser.calls), 1)
            call = parser._mineru_parser.calls[0]
            self.assertEqual(call["method"], "ocr")
            self.assertEqual(call["api_url"], "http://mineru")
            self.assertEqual(call["current_file"], str(docx_path))
            self.assertNotIn("docling_api_url", call)

    def test_generic_parse_document_uses_same_docx_routing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "mixed-generic.docx"
            _write_docx(docx_path, text="正文", include_image=True)
            parser = self._parser()

            parser.parse_document(
                docx_path,
                mineru_api_url="http://mineru",
                docling_api_url="http://docling",
            )

            self.assertEqual(parser._docling_parser.calls, [])
            self.assertEqual(len(parser._mineru_parser.calls), 1)
            self.assertEqual(parser._mineru_parser.calls[0]["method"], "ocr")

    def test_text_only_docx_uses_docling(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "text-only.docx"
            _write_docx(docx_path, text="只有正文")
            parser = self._parser(
                docling_result=[{"type": "text", "text": "只有正文"}]
            )

            result = parser.parse_office_doc(
                docx_path,
                mineru_api_url="http://mineru",
                docling_api_url="http://docling",
            )

            self.assertEqual(result[0]["text"], "只有正文")
            self.assertEqual(len(parser._docling_parser.calls), 1)
            self.assertEqual(parser._mineru_parser.calls, [])
            call = parser._docling_parser.calls[0]
            self.assertEqual(call["docling_api_url"], "http://docling")
            self.assertNotIn("mineru_api_url", call)

    def test_non_image_drawing_does_not_trigger_mineru(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "text-with-line-shape.docx"
            _write_docx(docx_path, text="正文", include_drawing=True)
            parser = self._parser(
                docling_result=[{"type": "text", "text": "正文"}]
            )

            parser.parse_office_doc(docx_path)

            self.assertEqual(len(parser._docling_parser.calls), 1)
            self.assertEqual(parser._mineru_parser.calls, [])

    def test_docx_without_text_or_images_uses_mineru_ocr(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "empty.docx"
            _write_docx(docx_path)
            parser = self._parser(docling_result=[])

            parser.parse_office_doc(docx_path)

            self.assertEqual(parser._docling_parser.calls, [])
            self.assertEqual(len(parser._mineru_parser.calls), 1)
            self.assertEqual(parser._mineru_parser.calls[0]["method"], "ocr")

    def test_text_only_docx_falls_back_when_docling_returns_no_text(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            docx_path = Path(temp_dir) / "docling-empty.docx"
            _write_docx(docx_path, text="正文")
            parser = self._parser(docling_result=[{"type": "image", "img_path": "x"}])

            parser.parse_office_doc(docx_path)

            self.assertEqual(len(parser._docling_parser.calls), 1)
            self.assertEqual(len(parser._mineru_parser.calls), 1)
            self.assertEqual(parser._mineru_parser.calls[0]["method"], "ocr")

    def test_mineru_reader_finds_hybrid_ocr_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            file_stem = "截图材料"
            result_dir = output_dir / file_stem / "hybrid_ocr"
            result_dir.mkdir(parents=True)
            (result_dir / f"{file_stem}.md").write_text(
                "识别出的文字", encoding="utf-8"
            )
            (result_dir / f"{file_stem}_content_list.json").write_text(
                json.dumps(
                    [
                        {
                            "type": "text",
                            "text": "识别出的文字",
                            "page_idx": 0,
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            content_list, markdown = MineruParser._read_output_files(
                output_dir, file_stem, method="ocr"
            )

            self.assertEqual(content_list[0]["text"], "识别出的文字")
            self.assertEqual(markdown, "识别出的文字")


if __name__ == "__main__":
    unittest.main()

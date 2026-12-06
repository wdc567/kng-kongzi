import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from pypdf import PdfReader

from kng_app.core import get_scan_supported_extensions
from raganything.batch import _is_document_storage_healthy
from raganything.parser import HybridParser, Parser
from raganything.processor import ProcessorMixin


class _FakeMineruParser:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or [
            {"type": "text", "text": "OCR text", "page_idx": 0}
        ]

    def parse_pdf(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class _FakeDocStatusStorage:
    def __init__(self):
        self.data = {}

    async def get_by_id(self, doc_id):
        return self.data.get(doc_id)

    async def upsert(self, records):
        self.data.update(records)

    async def index_done_callback(self):
        return None


class HybridImageRoutingTests(unittest.TestCase):
    def _parser(self):
        parser = HybridParser()
        parser._mineru_parser = _FakeMineruParser()
        return parser

    def test_hybrid_scan_adds_images_without_changing_other_modes(self):
        hybrid_extensions = get_scan_supported_extensions("hybrid")
        default_extensions = get_scan_supported_extensions(None)
        mineru_extensions = get_scan_supported_extensions("mineru")
        docling_extensions = get_scan_supported_extensions("docling")

        for extension in Parser.IMAGE_FORMATS:
            self.assertIn(extension, hybrid_extensions)
            self.assertIn(extension, default_extensions)
            self.assertNotIn(extension, mineru_extensions)
            self.assertNotIn(extension, docling_extensions)

    def test_single_image_is_retained_as_pdf_and_parsed_with_ocr(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "alpha.PNG"
            output = root / "output"
            image = Image.new("RGBA", (20, 10), (255, 0, 0, 128))
            image.save(source)
            image.close()
            parser = self._parser()

            result = parser.parse_image(
                source,
                output_dir=str(output),
                api_url="http://mineru",
                docling_api_url="http://docling",
            )

            generated_pdf = output / "alpha.pdf"
            self.assertTrue(generated_pdf.exists())
            self.assertGreater(generated_pdf.stat().st_size, 100)
            self.assertEqual(result[0]["text"], "OCR text")
            self.assertEqual(len(parser._mineru_parser.calls), 1)
            call = parser._mineru_parser.calls[0]
            self.assertEqual(call["pdf_path"], generated_pdf)
            self.assertEqual(call["method"], "ocr")
            self.assertEqual(call["current_file"], str(source))
            self.assertEqual(call["api_url"], "http://mineru")
            self.assertNotIn("docling_api_url", call)

    def test_multiframe_gif_becomes_multipage_pdf(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "pages.GIF"
            output = root / "output"
            frames = [
                Image.new("RGB", (12, 8), "red"),
                Image.new("RGB", (12, 8), "blue"),
            ]
            frames[0].save(
                source,
                save_all=True,
                append_images=frames[1:],
                duration=10,
                loop=0,
            )
            for frame in frames:
                frame.close()
            parser = self._parser()

            parser.parse_image(source, output_dir=str(output))

            generated_pdf = output / "pages.pdf"
            self.assertEqual(len(PdfReader(generated_pdf).pages), 2)

    def test_invalid_image_does_not_leave_a_pdf(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "broken.jpg"
            output = root / "output"
            source.write_bytes(b"not an image")
            parser = self._parser()

            with self.assertRaisesRegex(RuntimeError, "broken.jpg"):
                parser.parse_image(source, output_dir=str(output))

            self.assertFalse((output / "broken.pdf").exists())
            self.assertEqual(parser._mineru_parser.calls, [])

    def test_hybrid_image_route_has_versioned_cache_signature(self):
        processor = object.__new__(ProcessorMixin)
        processor.config = SimpleNamespace(parser="hybrid")

        signature = processor._get_parser_routing_signature("scan.JpG")

        self.assertEqual(signature, "hybrid-image-pdf-mineru-ocr-text-v2")

    def test_image_ocr_result_is_normalized_to_text_without_multimodal_items(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "mixed.jpg"
            output = root / "output"
            image = Image.new("RGB", (20, 10), "white")
            image.save(source)
            image.close()
            parser = HybridParser()
            parser._mineru_parser = _FakeMineruParser(
                [
                    {"type": "image", "img_path": "page.jpg", "page_idx": 0},
                    {
                        "type": "table",
                        "table_body": "<table><tr><td>姓名</td></tr></table>",
                        "page_idx": 0,
                    },
                    {"type": "header", "text": "教师名单", "page_idx": 0},
                    {"type": "text", "text": "辽宁师范大学", "page_idx": 0},
                ]
            )

            result = parser.parse_image(source, output_dir=str(output))

            self.assertTrue(result)
            self.assertTrue(all(item["type"] == "text" for item in result))
            merged = "\n".join(item["text"] for item in result)
            self.assertIn("姓名", merged)
            self.assertIn("教师名单", merged)
            self.assertIn("辽宁师范大学", merged)
            self.assertNotIn("page.jpg", merged)

    def test_image_only_mineru_result_returns_no_text(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "photo.jpg"
            image = Image.new("RGB", (20, 10), "white")
            image.save(source)
            image.close()
            parser = HybridParser()
            parser._mineru_parser = _FakeMineruParser(
                [{"type": "image", "img_path": "page.jpg", "page_idx": 0}]
            )

            result = parser.parse_image(source, output_dir=str(root / "output"))

            self.assertEqual(result, [])


class EmptyImageCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_without_ocr_text_is_recorded_as_completed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "photo.jpg"
            source.write_bytes(b"image bytes")
            storage = _FakeDocStatusStorage()
            progress_events = []

            class Harness(ProcessorMixin):
                async def _ensure_lightrag_initialized(self):
                    return None

                async def parse_document(self, *args, **kwargs):
                    return [], "doc-empty-image"

            harness = Harness()
            harness.logger = SimpleNamespace(
                info=lambda *args, **kwargs: None,
                debug=lambda *args, **kwargs: None,
                warning=lambda *args, **kwargs: None,
                error=lambda *args, **kwargs: None,
            )
            harness.config = SimpleNamespace(
                parser="hybrid",
                parser_output_dir=str(Path(temp_dir) / "output"),
                parse_method="auto",
                display_content_stats=False,
                content_format="mineru",
                enable_image_processing=False,
                enable_table_processing=False,
                enable_equation_processing=False,
                mineru_api_url="",
                docling_api_url="",
                use_full_path=False,
            )
            harness.lightrag = SimpleNamespace(
                doc_status=storage,
                chunk_token_size=1200,
                chunk_overlap_token_size=100,
                skip_entity_extraction=False,
            )

            async def progress_callback(**kwargs):
                progress_events.append(kwargs)

            result = await harness.process_document_complete(
                str(source), progress_callback=progress_callback
            )

            self.assertTrue(result)
            self.assertEqual(len(storage.data), 1)
            status = next(iter(storage.data.values()))
            self.assertEqual(status["status"], "processed")
            self.assertEqual(status["chunks_count"], 0)
            self.assertEqual(status["chunks_list"], [])
            self.assertEqual(status["file_path"], source.name)
            self.assertTrue(
                any(event.get("current_file_stage") == "completed" for event in progress_events)
            )
            doc_id = next(iter(storage.data))
            healthy, reason = _is_document_storage_healthy(
                doc_id,
                status,
                full_docs={},
                kv_chunks={},
                vdb_chunks=[],
            )
            self.assertTrue(healthy, reason)


if __name__ == "__main__":
    unittest.main()

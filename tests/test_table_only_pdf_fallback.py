import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from raganything.processor import ProcessorMixin


class _Logger:
    def info(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


class _DocStatusStorage:
    def __init__(self):
        self.data = {}

    async def get_by_id(self, doc_id):
        return self.data.get(doc_id)

    async def upsert(self, records):
        self.data.update(records)

    async def delete(self, doc_ids):
        for doc_id in doc_ids:
            self.data.pop(doc_id, None)

    async def index_done_callback(self):
        pass


class _Harness(ProcessorMixin):
    def __init__(self):
        self.logger = _Logger()
        self.config = SimpleNamespace(
            parser="hybrid",
            parser_output_dir="output",
            parse_method="auto",
            display_content_stats=False,
            content_format="mineru",
            enable_image_processing=True,
            enable_table_processing=False,
            enable_equation_processing=True,
            mineru_api_url="",
            docling_api_url="",
            use_full_path=False,
        )
        self.lightrag = SimpleNamespace(
            doc_status=_DocStatusStorage(),
            chunk_token_size=1200,
            chunk_overlap_token_size=100,
            skip_entity_extraction=False,
        )
        self.multimodal_calls = []

    async def _ensure_lightrag_initialized(self):
        return {"success": True}

    async def parse_document(self, *args, **kwargs):
        return (
            [
                {
                    "type": "table",
                    "table_caption": ["人员名单"],
                    "table_body": (
                        "<table><tr><th>姓名</th><th>单位</th></tr>"
                        "<tr><td>张三</td><td>孔子学院</td></tr></table>"
                    ),
                    "table_footnote": ["数据截至 2026 年"],
                    "page_idx": 0,
                }
            ],
            "doc-table-only",
        )

    async def _record_ingestion_source_metadata(self, *args, **kwargs):
        return True

    async def _process_multimodal_content(self, *args, **kwargs):
        self.multimodal_calls.append((args, kwargs))

    async def _mark_multimodal_processing_complete(self, doc_id):
        pass


class DisabledTableNormalizationTests(unittest.TestCase):
    def test_table_only_pdf_is_flattened_to_text(self):
        content = [
            {
                "type": "table",
                "table_caption": ["人员名单"],
                "table_body": (
                    "<table><tr><th>姓名</th><th>单位</th></tr>"
                    "<tr><td>张三</td><td>孔子学院</td></tr></table>"
                ),
                "table_footnote": ["数据截至 2026 年"],
                "page_idx": 3,
            }
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.pdf", content, table_processing_enabled=False
        )

        self.assertEqual(converted, 1)
        self.assertEqual(normalized[0]["type"], "text")
        self.assertEqual(normalized[0]["page_idx"], 3)
        self.assertIn("人员名单", normalized[0]["text"])
        self.assertIn("姓名", normalized[0]["text"])
        self.assertIn("张三", normalized[0]["text"])
        self.assertIn("孔子学院", normalized[0]["text"])
        self.assertIn("数据截至 2026 年", normalized[0]["text"])
        self.assertNotIn("<table", normalized[0]["text"])

    def test_mixed_text_and_table_pdf_flattens_table_when_processing_is_disabled(self):
        content = [
            {"type": "text", "text": "正文", "page_idx": 0},
            {
                "type": "table",
                "table_body": "<table><tr><td>值</td></tr></table>",
                "page_idx": 0,
            },
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.pdf", content, table_processing_enabled=False
        )

        self.assertEqual(converted, 1)
        self.assertEqual([item["type"] for item in normalized], ["text", "text"])
        self.assertEqual(normalized[0]["text"], "正文")
        self.assertEqual(normalized[1]["text"], "值")

    def test_plain_text_table_body_is_supported(self):
        content = [
            {
                "type": "table",
                "table_body": "姓名  单位\n张三  孔子学院",
                "page_idx": 0,
            }
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.pdf", content, table_processing_enabled=False
        )

        self.assertEqual(converted, 1)
        self.assertEqual(normalized[0]["text"], "姓名 单位\n张三 孔子学院")

    def test_caption_without_table_body_is_not_reported_as_successful_text(self):
        content = [
            {
                "type": "table",
                "table_caption": ["人员名单"],
                "table_body": "",
                "page_idx": 0,
            }
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.pdf", content, table_processing_enabled=False
        )

        self.assertEqual(converted, 0)
        self.assertEqual(normalized, content)

    def test_mixed_text_and_table_docx_flattens_table_when_processing_is_disabled(self):
        content = [
            {"type": "text", "text": "正文", "page_idx": 0},
            {
                "type": "table",
                "table_caption": "人员名单",
                "table_body": [["姓名", "单位"], ["张三", "孔子学院"]],
                "page_idx": 0,
            },
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.docx", content, table_processing_enabled=False
        )

        self.assertEqual(converted, 1)
        self.assertEqual([item["type"] for item in normalized], ["text", "text"])
        self.assertIn("人员名单", normalized[1]["text"])
        self.assertIn("姓名\t单位", normalized[1]["text"])
        self.assertIn("张三\t孔子学院", normalized[1]["text"])

    def test_doc_table_is_also_flattened_when_processing_is_disabled(self):
        content = [
            {
                "type": "table",
                "table_body": "<table><tr><td>旧版 Word 表格</td></tr></table>",
                "page_idx": 0,
            }
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.doc", content, table_processing_enabled=False
        )

        self.assertEqual(converted, 1)
        self.assertEqual(normalized[0]["text"], "旧版 Word 表格")

    def test_enabled_mixed_pdf_keeps_existing_multimodal_logic(self):
        content = [
            {"type": "text", "text": "正文", "page_idx": 0},
            {
                "type": "table",
                "table_body": "<table><tr><td>值</td></tr></table>",
                "page_idx": 0,
            },
        ]

        normalized, converted = ProcessorMixin._normalize_table_content_for_ingestion(
            "report.pdf", content, table_processing_enabled=True
        )

        self.assertEqual(converted, 0)
        self.assertEqual(normalized, content)


class TableOnlyPdfIngestionTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_scan_path_inserts_table_as_plain_text(self):
        harness = _Harness()

        with patch(
            "raganything.processor.insert_text_content", new_callable=AsyncMock
        ) as insert_text:
            result = await harness.process_document_complete("report.pdf")

        self.assertTrue(result)
        insert_text.assert_awaited_once()
        inserted_chunks = insert_text.await_args.kwargs["input"]
        self.assertEqual(len(inserted_chunks), 1)
        self.assertIn("张三", inserted_chunks[0])
        self.assertIn("孔子学院", inserted_chunks[0])
        self.assertEqual(harness.multimodal_calls, [])

    async def test_lightrag_api_path_inserts_table_as_plain_text(self):
        harness = _Harness()
        pipeline_status = {"history_messages": []}

        with (
            patch(
                "lightrag.kg.shared_storage.get_namespace_data",
                new=AsyncMock(return_value=pipeline_status),
            ),
            patch(
                "lightrag.kg.shared_storage.get_pipeline_status_lock",
                return_value=asyncio.Lock(),
            ),
            patch(
                "raganything.processor.insert_text_content_with_multimodal_content",
                new_callable=AsyncMock,
            ) as insert_text,
        ):
            result = await harness.process_document_complete_lightrag_api(
                "report.pdf"
            )

        self.assertTrue(result)
        insert_text.assert_awaited_once()
        inserted_chunks = insert_text.await_args.kwargs["input"]
        self.assertEqual(len(inserted_chunks), 1)
        self.assertIn("张三", inserted_chunks[0])
        self.assertIn("孔子学院", inserted_chunks[0])


if __name__ == "__main__":
    unittest.main()

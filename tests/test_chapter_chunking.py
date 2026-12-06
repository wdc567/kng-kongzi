import unittest

from raganything.utils import (
    get_heading_level,
    has_chapter_structure,
    separate_content_by_chapters,
)


class ChapterChunkingTests(unittest.TestCase):
    def test_docling_heading_metadata_takes_priority(self):
        content = [
            {"type": "text", "text": "规划标题", "label": "title", "page_idx": 0},
            {"type": "text", "text": "前言" * 80, "label": "paragraph", "page_idx": 0},
            {
                "type": "text",
                "text": "第一章 建设基础",
                "label": "section_header",
                "level": 1,
                "page_idx": 2,
            },
            {"type": "text", "text": "章节正文" * 80, "label": "paragraph", "page_idx": 2},
        ]

        self.assertTrue(has_chapter_structure(content))
        chunks, multimodal, boundaries = separate_content_by_chapters(
            content, min_chunk_size=0
        )

        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0].startswith("规划标题"))
        self.assertTrue(chunks[1].startswith("第一章 建设基础"))
        self.assertEqual(boundaries[1][0], (0, 3))
        self.assertEqual(multimodal, [])

    def test_chinese_and_decimal_headings_are_inferred(self):
        content = [
            {"type": "text", "text": "说明文字" * 30, "page_idx": 0},
            {"type": "text", "text": "一、总体目标", "page_idx": 1},
            {"type": "text", "text": "总体目标正文" * 40, "page_idx": 1},
            {"type": "text", "text": "1.1 建设任务", "page_idx": 2},
            {"type": "text", "text": "建设任务正文" * 40, "page_idx": 2},
        ]

        chunks, _, boundaries = separate_content_by_chapters(
            content, min_chunk_size=0
        )

        self.assertEqual(len(chunks), 3)
        self.assertTrue(chunks[1].startswith("一、总体目标"))
        self.assertTrue(chunks[2].startswith("1.1 建设任务"))
        self.assertEqual(boundaries[2][0], (0, 3))

    def test_list_items_and_sentences_are_not_headings(self):
        content = [
            {"type": "text", "text": "1. 这是普通列表项。", "page_idx": 0},
            {"type": "text", "text": "2. 这是另一个普通列表项。", "page_idx": 0},
            {"type": "text", "text": "普通正文。", "page_idx": 0},
        ]

        self.assertFalse(has_chapter_structure(content))
        self.assertIsNone(get_heading_level(content[0]))

    def test_multimodal_items_are_preserved(self):
        content = [
            {"type": "text", "text": "第一章 概述", "page_idx": 0},
            {"type": "text", "text": "正文" * 100, "page_idx": 0},
            {"type": "image", "img_path": "image.png", "page_idx": 0},
        ]

        chunks, multimodal, _ = separate_content_by_chapters(
            content, min_chunk_size=0
        )

        self.assertEqual(len(chunks), 1)
        self.assertEqual(multimodal[0]["img_path"], "image.png")

if __name__ == "__main__":
    unittest.main()

import logging
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from kng_app.core import kng
from raganything.batch import BatchMixin


class _BatchHarness(BatchMixin):
    def __init__(self):
        self.processed_files = []
        self.logger = logging.getLogger("evaluation-xlsx-exclusion-test")
        self.config = SimpleNamespace(
            parser_output_dir="",
            parse_method="auto",
            supported_file_extensions=[".xlsx"],
            recursive_folder_processing=True,
            max_concurrent_files=1,
        )

    async def _ensure_lightrag_initialized(self):
        return None

    async def process_document_complete(self, file_path: str, **kwargs):
        self.processed_files.append(Path(file_path))
        return True


def _build_school_tree(root: Path) -> tuple[Path, Path]:
    school = root / "School A"
    school.mkdir()
    (school / "1.1.1.1-Evaluation point").mkdir()
    evaluation_workbook = school / "evaluation-points.xlsx"
    evaluation_workbook.write_bytes(b"evaluation workbook")
    material_workbook = school / "1.1.1.1-Evaluation point" / "material.xlsx"
    material_workbook.write_bytes(b"material workbook")
    return evaluation_workbook, material_workbook


def test_evaluation_point_workbook_is_identified_from_each_school_root():
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        evaluation_workbook, _ = _build_school_tree(root)
        instance = object.__new__(kng)
        instance.input_dir = str(root)

        assert instance.get_evaluation_point_excel_files() == [evaluation_workbook]
        assert instance.get_ignored_xlsx_file_paths() == [
            "School A/evaluation-points.xlsx"
        ]


@pytest.mark.asyncio
async def test_batch_scan_excludes_only_the_evaluation_point_workbook():
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        evaluation_workbook, material_workbook = _build_school_tree(root)
        harness = _BatchHarness()

        await harness.process_folder_complete(
            str(root),
            output_dir=root / "output",
            file_extensions=[".xlsx"],
            recursive=True,
            max_workers=1,
            cleanup_deleted_files=False,
            display_stats=False,
            exclude_files=[evaluation_workbook],
        )

        assert harness.processed_files == [material_workbook]

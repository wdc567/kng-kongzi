import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from kng_app.office_file_converter import (
    canonical_material_filename,
    convert_legacy_office_files,
)


REQUIRED_MEMBER_BY_EXTENSION = {
    ".docx": "word/document.xml",
    ".pptx": "ppt/presentation.xml",
    ".xlsx": "xl/workbook.xml",
}


def _write_valid_ooxml(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(REQUIRED_MEMBER_BY_EXTENSION[path.suffix], "<xml />")


def _fake_soffice(command, **_kwargs):
    output_dir = Path(command[command.index("--outdir") + 1])
    source_path = Path(command[-1])
    target_extension = f".{command[command.index('--convert-to') + 1]}"
    _write_valid_ooxml(output_dir / f"{source_path.stem}{target_extension}")
    return subprocess.CompletedProcess(command, 0, stdout="converted", stderr="")


class OfficeFileConverterTests(unittest.TestCase):
    def test_canonical_material_filename_ignores_office_version(self):
        self.assertEqual(
            canonical_material_filename("学校规划.doc"),
            canonical_material_filename("学校规划.DOCX"),
        )
        self.assertEqual(
            canonical_material_filename("汇报.ppt"),
            canonical_material_filename("汇报.pptx"),
        )
        self.assertEqual(
            canonical_material_filename("数据.xls"),
            canonical_material_filename("数据.xlsx"),
        )

    def test_convert_and_archive_all_legacy_office_formats(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_dir = root / "input"
            archive_dir = root / "archive"
            school_dir = input_dir / "学校"
            school_dir.mkdir(parents=True)

            for filename in ("材料.doc", "汇报.ppt", "数据.xls"):
                (school_dir / filename).write_bytes(b"legacy office content")

            summary = convert_legacy_office_files(
                input_dir,
                archive_dir,
                soffice_path="fake-soffice",
                run_command=_fake_soffice,
            )

            self.assertEqual(summary["converted"], 3)
            self.assertEqual(summary["failed"], 0)
            for filename in ("材料.docx", "汇报.pptx", "数据.xlsx"):
                self.assertTrue((school_dir / filename).is_file())
            for filename in ("材料.doc", "汇报.ppt", "数据.xls"):
                self.assertFalse((school_dir / filename).exists())
                self.assertTrue((archive_dir / "学校" / filename).is_file())
            self.assertTrue(
                (archive_dir / "office_conversion_manifest.json").is_file()
            )

            second_run = convert_legacy_office_files(
                input_dir,
                archive_dir,
                soffice_path="fake-soffice",
                run_command=_fake_soffice,
            )
            self.assertEqual(second_run["converted"], 0)
            self.assertEqual(second_run["archived_existing"], 0)

    def test_existing_valid_target_wins_and_legacy_source_is_archived(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_dir = root / "input"
            archive_dir = root / "archive"
            input_dir.mkdir()
            (input_dir / "材料.doc").write_bytes(b"legacy")
            _write_valid_ooxml(input_dir / "材料.docx")

            def unexpected_command(*_args, **_kwargs):
                raise AssertionError(
                    "LibreOffice should not run when a valid target exists"
                )

            summary = convert_legacy_office_files(
                input_dir,
                archive_dir,
                run_command=unexpected_command,
            )

            self.assertEqual(summary["archived_existing"], 1)
            self.assertEqual(summary["converted"], 0)
            self.assertTrue((input_dir / "材料.docx").is_file())
            self.assertFalse((input_dir / "材料.doc").exists())
            self.assertTrue((archive_dir / "材料.doc").is_file())

    def test_invalid_existing_target_keeps_legacy_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_dir = root / "input"
            archive_dir = root / "archive"
            input_dir.mkdir()
            (input_dir / "材料.doc").write_bytes(b"legacy")
            (input_dir / "材料.docx").write_bytes(b"invalid target")

            summary = convert_legacy_office_files(input_dir, archive_dir)

            self.assertEqual(summary["failed"], 1)
            self.assertTrue((input_dir / "材料.doc").is_file())
            self.assertTrue((input_dir / "材料.docx").is_file())


if __name__ == "__main__":
    unittest.main()

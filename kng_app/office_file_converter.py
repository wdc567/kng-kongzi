"""Normalize legacy Microsoft Office files to OOXML formats.

The module can be used as a library during server startup or as a standalone
maintenance command:

    python office_file_converter.py <input_dir>

Successful conversions are placed beside the source file.  The original file
is then moved to a recoverable archive outside the input tree so scanners do
not index both versions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Callable


LEGACY_OFFICE_EXTENSIONS = {
    ".doc": ".docx",
    ".ppt": ".pptx",
    ".xls": ".xlsx",
}

OFFICE_CANONICAL_EXTENSIONS = {
    ".doc": ".docx",
    ".docx": ".docx",
    ".ppt": ".pptx",
    ".pptx": ".pptx",
    ".xls": ".xlsx",
    ".xlsx": ".xlsx",
}

OOXML_REQUIRED_MEMBERS = {
    ".docx": "word/document.xml",
    ".pptx": "ppt/presentation.xml",
    ".xlsx": "xl/workbook.xml",
}


def canonical_material_filename(filename: str) -> str:
    """Return an extension-insensitive matching key for Office filenames."""
    name = Path(str(filename).strip()).name
    path = Path(name)
    normalized_stem = unicodedata.normalize("NFKC", path.stem).strip().casefold()
    suffix = path.suffix.casefold()
    canonical_suffix = OFFICE_CANONICAL_EXTENSIONS.get(suffix, suffix)
    return f"{normalized_stem}{canonical_suffix}"


def find_soffice_executable() -> Path | None:
    """Locate LibreOffice's headless conversion executable."""
    candidates = [
        shutil.which("soffice.com"),
        shutil.which("soffice"),
        shutil.which("libreoffice"),
        r"C:\Program Files\LibreOffice\program\soffice.com",
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.com",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ]
    return next(
        (Path(candidate) for candidate in candidates if candidate and Path(candidate).is_file()),
        None,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_ooxml(path: Path, target_extension: str) -> None:
    required_member = OOXML_REQUIRED_MEMBERS[target_extension]
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("LibreOffice did not create a non-empty output file")
    if not zipfile.is_zipfile(path):
        raise RuntimeError(f"Converted {target_extension} file is not a valid OOXML archive")
    with zipfile.ZipFile(path) as archive:
        if required_member not in archive.namelist():
            raise RuntimeError(
                f"Converted {target_extension} file is missing {required_member}"
            )


def _unique_archive_path(archive_path: Path, source_hash: str) -> Path:
    if not archive_path.exists():
        return archive_path
    return archive_path.with_name(
        f"{archive_path.stem}.{source_hash[:12]}{archive_path.suffix}"
    )


def _write_manifest(manifest_path: Path, manifest: dict[str, Any]) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = manifest_path.with_name(
        f"{manifest_path.name}.{os.getpid()}.tmp"
    )
    temp_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temp_path, manifest_path)


def _convert_one(
    source_path: Path,
    target_path: Path,
    soffice_path: Path,
    run_command: Callable[..., Any],
) -> None:
    target_extension = target_path.suffix.casefold()
    work_dir = Path(tempfile.mkdtemp(prefix="kng_office_convert_"))
    try:
        input_dir = work_dir / "input"
        output_dir = work_dir / "output"
        profile_dir = work_dir / "profile"
        input_dir.mkdir()
        output_dir.mkdir()

        # A short temporary path avoids Windows MAX_PATH failures.
        temporary_source = input_dir / source_path.name
        shutil.copy2(source_path, temporary_source)

        command = [
            str(soffice_path),
            "--headless",
            f"-env:UserInstallation={profile_dir.as_uri()}",
            "--convert-to",
            target_extension.lstrip("."),
            "--outdir",
            str(output_dir),
            str(temporary_source),
        ]
        subprocess_kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 180,
            "check": False,
        }
        if os.name == "nt":
            subprocess_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        result = run_command(command, **subprocess_kwargs)
        converted_path = output_dir / f"{source_path.stem}{target_extension}"
        if result.returncode != 0 or not converted_path.is_file():
            detail = (result.stderr or result.stdout or "no output file").strip()
            raise RuntimeError(
                f"LibreOffice conversion failed with code {result.returncode}: "
                f"{detail[:500]}"
            )

        _validate_ooxml(converted_path, target_extension)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_target = target_path.with_name(
            f"{target_path.name}.{os.getpid()}.tmp"
        )
        shutil.copy2(converted_path, temporary_target)
        os.replace(temporary_target, target_path)
        shutil.copystat(source_path, target_path)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def convert_legacy_office_files(
    input_dir: str | Path,
    archive_dir: str | Path | None = None,
    *,
    soffice_path: str | Path | None = None,
    dry_run: bool = False,
    run_command: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Convert all legacy Office files under ``input_dir``.

    Conversion errors are collected in the returned summary and do not abort
    processing of other files.  Unexpected configuration errors, such as an
    archive directory inside the input tree, raise ``ValueError``.
    """
    input_root = Path(input_dir).expanduser().resolve()
    if not input_root.is_dir():
        return {
            "input_dir": str(input_root),
            "archive_dir": None,
            "converted": 0,
            "archived_existing": 0,
            "failed": 0,
            "skipped": 0,
            "entries": [],
        }

    archive_root = (
        Path(archive_dir).expanduser().resolve()
        if archive_dir
        else input_root.parent / f"{input_root.name}_legacy_office_backup"
    )
    try:
        archive_root.relative_to(input_root)
    except ValueError:
        pass
    else:
        raise ValueError("Legacy Office archive directory must be outside input_dir")

    manifest_path = archive_root / "office_conversion_manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {"version": 1, "entries": {}}
    else:
        manifest = {"version": 1, "entries": {}}
    manifest.setdefault("entries", {})

    legacy_files = sorted(
        (
            path
            for path in input_root.rglob("*")
            if path.is_file()
            and not path.name.startswith("~$")
            and path.suffix.casefold() in LEGACY_OFFICE_EXTENSIONS
        ),
        key=lambda path: path.as_posix().casefold(),
    )

    summary: dict[str, Any] = {
        "input_dir": str(input_root),
        "archive_dir": str(archive_root),
        "converted": 0,
        "archived_existing": 0,
        "failed": 0,
        "skipped": 0,
        "entries": [],
    }
    resolved_soffice = Path(soffice_path) if soffice_path else None

    for source_path in legacy_files:
        relative_source = source_path.relative_to(input_root)
        target_extension = LEGACY_OFFICE_EXTENSIONS[source_path.suffix.casefold()]
        target_path = source_path.with_suffix(target_extension)
        source_hash = _sha256(source_path)
        entry: dict[str, Any] = {
            "source": relative_source.as_posix(),
            "target": target_path.relative_to(input_root).as_posix(),
            "source_sha256": source_hash,
            "timestamp": time.time(),
        }
        target_preexisted = target_path.is_file()

        try:
            if dry_run:
                entry["status"] = (
                    "would_archive_existing"
                    if target_preexisted
                    else "would_convert"
                )
                summary["skipped"] += 1
                summary["entries"].append(entry)
                continue

            if target_preexisted:
                _validate_ooxml(target_path, target_extension)
            else:
                if resolved_soffice is None:
                    resolved_soffice = find_soffice_executable()
                if resolved_soffice is None:
                    raise RuntimeError(
                        "LibreOffice executable was not found; legacy file was kept"
                    )
                _convert_one(
                    source_path,
                    target_path,
                    resolved_soffice,
                    run_command,
                )

            archive_path = _unique_archive_path(
                archive_root / relative_source,
                source_hash,
            )
            archive_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source_path), str(archive_path))

            entry["archive"] = archive_path.relative_to(archive_root).as_posix()
            entry["status"] = (
                "archived_existing_target"
                if target_preexisted
                else "converted"
            )
            if target_preexisted:
                summary["archived_existing"] += 1
            else:
                summary["converted"] += 1
        except Exception as error:
            # If this run created a target but could not archive its source,
            # remove the new target so the scanner never sees both copies.
            if not target_preexisted and target_path.exists() and source_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            entry["status"] = "failed"
            entry["error"] = str(error)
            summary["failed"] += 1

        summary["entries"].append(entry)
        manifest["entries"][relative_source.as_posix()] = entry
        manifest["updated_at"] = time.time()
        try:
            _write_manifest(manifest_path, manifest)
        except OSError as manifest_error:
            # Conversion itself has already completed.  Keep processing and
            # surface the bookkeeping error without misreporting the file as
            # an unsuccessful conversion.
            entry["manifest_error"] = str(manifest_error)

    return summary


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert .doc/.ppt/.xls files to .docx/.pptx/.xlsx"
    )
    parser.add_argument("input_dir", help="Input directory to normalize")
    parser.add_argument(
        "--archive-dir",
        help="Archive directory for original legacy files (must be outside input_dir)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List planned actions without changing files",
    )
    args = parser.parse_args()

    summary = convert_legacy_office_files(
        args.input_dir,
        archive_dir=args.archive_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

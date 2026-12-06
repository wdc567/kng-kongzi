"""Standalone KnG CLI and compatibility imports."""

from kng_app.core import (
    FileInfo,
    FileProgress,
    ScanProgress,
    configure_logging,
    get_scan_supported_extensions,
    kng,
    main,
    run_cli,
)

__all__ = [
    "FileInfo", "FileProgress", "ScanProgress", "configure_logging",
    "get_scan_supported_extensions", "kng", "main",
]


if __name__ == "__main__":
    run_cli()

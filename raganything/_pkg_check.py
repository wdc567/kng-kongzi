"""
Lightweight package availability checks for optional dependencies.

Used to give clear error messages when heavy packages (torch, docling)
are not installed in API-only mode.
"""

import importlib


def is_mineru_core_installed() -> bool:
    """Check if mineru[core] (with ML models) is installed.

    The base mineru package provides the CLI client.
    The [core] extra adds torch and ML models for local processing.

    If KNG_MINERU_EXE is set, an external mineru executable is used,
    so torch is not required in the Python environment.
    """
    import os
    if os.environ.get("KNG_MINERU_EXE"):
        return True
    try:
        importlib.import_module("torch")
        return True
    except ImportError:
        return False


def is_docling_installed() -> bool:
    """Check if the docling Python package is importable."""
    try:
        importlib.import_module("docling")
        return True
    except ImportError:
        return False

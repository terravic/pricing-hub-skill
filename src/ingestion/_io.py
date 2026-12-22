"""Shared structured JSON/YAML, directory listing, and PDF I/O helpers for ingestion parsers."""

import json
from pathlib import Path
from typing import Any, List, Optional, Tuple
from src.config import load_yaml

STRUCTURED_EXTENSIONS = (".json", ".yaml", ".yml")
YAML_EXTENSIONS = (".yaml", ".yml")


def list_directory_files(dir_path: Path | str) -> Tuple[List[Path], Optional[str]]:
    """Validates a directory path and returns its immediate regular files sorted by name."""
    if isinstance(dir_path, str):
        if not dir_path.strip():
            return [], f"Directory does not exist: {dir_path!r}"
        directory = Path(dir_path)
    elif isinstance(dir_path, Path):
        directory = dir_path
    else:
        return [], f"Directory does not exist: {dir_path!r}"

    try:
        entries = list(directory.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return [], f"Directory does not exist: {dir_path}"
    except (OSError, ValueError) as exc:
        return [], f"Cannot read directory {dir_path!r}: {exc}"

    files: List[Path] = []
    for entry in entries:
        try:
            if entry.is_file():
                files.append(entry)
        except OSError:
            continue
    files.sort(key=lambda p: p.name)
    return files, None


def load_structured_file(path: Path | str) -> Any:
    """Loads a JSON or YAML file using C-accelerated YAML loading when available."""
    file_path = Path(path)
    with open(file_path, "r", encoding="utf-8-sig") as f:
        if file_path.suffix.lower() in YAML_EXTENSIONS:
            return load_yaml(f)
        return json.load(f)


def extract_pdf_text(reader: Any) -> str:
    """Extracts concatenated plain text from an already-opened pypdf.PdfReader."""
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def read_pdf_text(path: Path | str) -> str:
    """Opens a PDF with pypdf and extracts its plain text."""
    import pypdf

    return extract_pdf_text(pypdf.PdfReader(str(path)))

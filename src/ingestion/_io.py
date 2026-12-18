"""Shared structured JSON/YAML and PDF I/O helpers for ingestion parsers."""

import json
from pathlib import Path
from typing import Any
from src.config import load_yaml

STRUCTURED_EXTENSIONS = (".json", ".yaml", ".yml")
YAML_EXTENSIONS = (".yaml", ".yml")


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

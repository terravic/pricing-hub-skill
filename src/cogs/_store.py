"""Shared member benefits loader for Member and Benefit cogs."""

import json
from typing import Any, Dict, Optional
from src.config import resolve_data_path


def load_member_benefits(benefits_file: Optional[str] = None) -> Dict[str, Any]:
    """Loads the member benefits & accumulators JSON registry directly (no TOCTOU pre-check)."""
    if benefits_file is not None:
        if not isinstance(benefits_file, str) or not benefits_file.strip():
            raise FileNotFoundError(f"Benefits file not found: {benefits_file!r}")
        path = benefits_file
    else:
        path = resolve_data_path("benefits", "member_benefits_accumulators.json")
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Benefits file not found: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Benefits file at {path} must contain a JSON object, got {type(data).__name__}.")
    return data

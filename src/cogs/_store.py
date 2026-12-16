"""Shared member benefits loader for Member and Benefit cogs."""

import json
from typing import Any, Dict, Optional
from src.config import resolve_data_path


def load_member_benefits(benefits_file: Optional[str] = None) -> Dict[str, Any]:
    """Loads the member benefits & accumulators JSON registry directly (no TOCTOU pre-check)."""
    path = benefits_file or resolve_data_path("benefits", "member_benefits_accumulators.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Benefits file not found: {path}") from exc

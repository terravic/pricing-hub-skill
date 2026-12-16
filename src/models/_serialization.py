"""Shared stdlib dataclass serialization helper for domain models."""

from dataclasses import asdict
from enum import Enum
from typing import Any, Dict, List, Tuple


def _enum_dict_factory(items: List[Tuple[str, Any]]) -> Dict[str, Any]:
    return {k: (v.value if isinstance(v, Enum) else v) for k, v in items}


def dataclass_to_dict(obj: Any) -> Dict[str, Any]:
    """Serializes a dataclass instance to a plain dict, unwrapping Enum values."""
    return asdict(obj, dict_factory=_enum_dict_factory)

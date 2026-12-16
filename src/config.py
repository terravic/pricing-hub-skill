"""Shared configuration loader, YAML helper, date parser, and repository path resolution."""

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, IO, Optional, TypeVar
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = REPO_ROOT / "configs" / "pricing_hub_config.yaml"
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_T = TypeVar("_T", int, float)


def load_yaml(stream: IO[str] | str) -> Any:
    """Loads YAML using libyaml's C CSafeLoader when available, falling back to SafeLoader."""
    return yaml.load(stream, Loader=_YAML_LOADER)


@lru_cache(maxsize=2048)
def _parse_iso_date_cached(value: str) -> date:
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise ValueError(f"time data {value!r} does not match format '%Y-%m-%d'")
    return date.fromisoformat(value)


def parse_iso_date(value: Any) -> date:
    """Strictly parses hyphenated YYYY-MM-DD strings (rejecting Python 3.11+ compact/week forms)."""
    if not isinstance(value, str):
        raise ValueError(f"time data {value!r} does not match format '%Y-%m-%d'")
    return _parse_iso_date_cached(value)


@lru_cache(maxsize=4)
def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads pricing_hub_config.yaml, failing closed if the file is missing or invalid."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    with open(path, "r", encoding="utf-8") as f:
        data = load_yaml(f)
    if not isinstance(data, dict):
        raise ValueError(f"Pricing Hub config at {path} must be a YAML mapping.")
    return data


def get_sla_threshold(key: str, default: _T, override: Optional[_T] = None) -> _T:
    """Resolves a typed SLA threshold from override or pricing_hub_config.yaml."""
    if override is not None:
        return type(default)(override)
    raw = load_config().get("sla_thresholds", {}).get(key, default)
    return type(default)(raw)


def resolve_data_path(key: str, filename: Optional[str] = None, config_path: Optional[str] = None) -> str:
    """Resolves a configured data directory (and optional filename) relative to REPO_ROOT."""
    dirs = load_config(config_path).get("data_directories", {})
    rel_dir = dirs.get(key, f"data/{key}")
    target = Path(rel_dir)
    if not target.is_absolute():
        target = REPO_ROOT / target
    if filename:
        target = target / filename
    return str(target)

"""Shared configuration loader and repository path resolution for Pricing Hub."""

from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional, TypeVar
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = REPO_ROOT / "configs" / "pricing_hub_config.yaml"
_T = TypeVar("_T", int, float)


@lru_cache(maxsize=4)
def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads pricing_hub_config.yaml, failing closed if the file is missing or invalid."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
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

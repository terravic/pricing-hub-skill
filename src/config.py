"""Shared configuration loader, YAML helper, date parser, and repository path resolution."""

from datetime import date
from functools import lru_cache
import math
from pathlib import Path
from typing import Any, Dict, IO, Optional, Tuple, TypeVar, overload
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = REPO_ROOT / "configs" / "pricing_hub_config.yaml"
X12_EXTENSIONS: Tuple[str, ...] = (".x12", ".edi")
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_T = TypeVar("_T", int, float)


def is_finite_number(value: Any) -> bool:
    """Returns True if value is a finite int or float (rejecting bool, NaN, Inf, and oversized ints)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


@overload
def coerce_finite_number(
    value: Any,
    label: str,
    *,
    non_negative: bool = False,
) -> float: ...


@overload
def coerce_finite_number(
    value: Any,
    label: str,
    *,
    cast: type[_T],
    non_negative: bool = False,
) -> _T: ...


def coerce_finite_number(
    value: Any,
    label: str,
    *,
    cast: type[int] | type[float] = float,
    non_negative: bool = False,
) -> int | float:
    """Coerces value to a finite numeric type, failing closed on bool, non-numeric, NaN, Inf, and oversized ints."""
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number, got bool {value!r}.")
    if cast is int and isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(f"{label} must be a finite integer, got {value!r}.")
    try:
        num = cast(value)
        is_finite = math.isfinite(num)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a finite number, got {value!r}.") from exc
    if not is_finite:
        raise ValueError(f"{label} must be finite, got {value!r}.")
    if non_negative and num < 0:
        raise ValueError(f"{label} must be finite and non-negative, got {value!r}.")
    return num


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


@lru_cache(maxsize=8)
def _load_config_cached(resolved_path: str, mtime_ns: int, size: int) -> Dict[str, Any]:
    with open(resolved_path, "r", encoding="utf-8-sig") as f:
        data = load_yaml(f)
    if not isinstance(data, dict):
        raise ValueError(f"Pricing Hub config at {resolved_path} must be a YAML mapping.")
    return data


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads pricing_hub_config.yaml, failing closed if the file is missing or invalid."""
    if config_path is not None:
        if not isinstance(config_path, str) or not config_path.strip():
            raise ValueError("config_path must be a non-empty file path.")
        path = Path(config_path)
    else:
        path = DEFAULT_CONFIG_PATH
    stat = path.stat()
    return _load_config_cached(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


def _get_config_section(section: str, config_path: Optional[str] = None) -> Dict[str, Any]:
    raw_section = load_config(config_path).get(section)
    if raw_section is None:
        return {}
    if not isinstance(raw_section, dict):
        raise ValueError(f"Pricing Hub config section '{section}' must be a YAML mapping.")
    return raw_section


def get_sla_threshold(key: str, default: _T, override: Optional[_T] = None) -> _T:
    """Resolves a typed SLA threshold from override or pricing_hub_config.yaml."""
    raw: Any = override if override is not None else _get_config_section("sla_thresholds").get(key, default)
    return coerce_finite_number(raw, f"SLA threshold '{key}'", cast=type(default), non_negative=True)


def resolve_data_path(key: str, filename: Optional[str] = None, config_path: Optional[str] = None) -> str:
    """Resolves a configured data directory (and optional filename) relative to REPO_ROOT."""
    dirs = _get_config_section("data_directories", config_path)
    rel_dir = dirs.get(key, f"data/{key}")
    target = Path(rel_dir)
    if not target.is_absolute():
        target = REPO_ROOT / target
    if filename:
        target = target / filename
    return str(target)

"""Contract and Rate Card Ingestion Parser."""

from datetime import date
import math
from pathlib import Path
import re
from typing import Dict, List, Any, Tuple, Optional
from src.config import parse_iso_date
from src.ingestion._io import STRUCTURED_EXTENSIONS, extract_pdf_text, load_structured_file
from src.models.contract_models import ContractRateCard, DRGRule, PercentOfChargesRule, MPPRRule
from src.models.claim_models import LineOfBusiness

_REQUIRED_CONTRACT_FIELDS = (
    "contract_id",
    "contract_name",
    "line_of_business",
    "effective_start",
    "effective_end",
)
_CONTRACT_REF_RE = re.compile(r"Contract\s+Reference:\s*([A-Z0-9_-]+)")
_DATE_RANGE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(?:to|through)\s+(\d{4}-\d{2}-\d{2})")
_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_NPI_RE = re.compile(r"\b\d{10}\b")
_FEE_LINE_RE = re.compile(r"\b(\d{5}(?:-(?:26|TC))?)\b[^\n$]*\$([\d,]+\.\d{2})")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _try_parse_iso_date(value: Any) -> Optional[date]:
    try:
        return parse_iso_date(value)
    except ValueError:
        return None


def _parse_rate_map(
    raw: Any,
    field_name: str,
    code_label: str,
    errors: List[str],
    *,
    split_invalid_messages: bool = False,
) -> Dict[str, float]:
    rates: Dict[str, float] = {}
    if not isinstance(raw, dict):
        errors.append(f"Field '{field_name}' must be a mapping")
        return rates
    for code, rate in raw.items():
        if not _is_number(rate):
            msg = (
                f"Non-numeric rate encountered for {code_label} {code}: {rate}"
                if split_invalid_messages
                else f"Invalid {code_label} {code}: {rate}"
            )
            errors.append(msg)
        elif rate < 0:
            msg = (
                f"Negative rate encountered for {code_label} {code}: {rate}"
                if split_invalid_messages
                else f"Invalid {code_label} {code}: {rate}"
            )
            errors.append(msg)
        else:
            rates[str(code)] = float(rate)
    return rates


def _parse_drg_rules(raw: Any, errors: List[str]) -> Dict[str, DRGRule]:
    drg_rules: Dict[str, DRGRule] = {}
    if not isinstance(raw, dict):
        errors.append("Field 'drg_rules' must be a mapping")
        return drg_rules
    for code, drg_data in raw.items():
        if not isinstance(drg_data, dict):
            errors.append(f"DRG rule for {code} must be an object")
            continue
        base_rate = drg_data.get("base_rate", 0)
        rel_weight = drg_data.get("relative_weight", 0)
        if not _is_number(base_rate) or base_rate <= 0:
            errors.append(f"Invalid DRG base rate for {code}: {base_rate}")
            continue
        if not _is_number(rel_weight) or rel_weight <= 0:
            errors.append(f"Invalid DRG relative weight for {code}: {rel_weight}")
            continue
        if "outlier_threshold" in drg_data:
            threshold = drg_data["outlier_threshold"]
            if not _is_number(threshold) or threshold < 0:
                errors.append(f"Invalid DRG outlier_threshold for {code}: {threshold}")
                continue
        if "outlier_marginal_rate" in drg_data:
            marginal = drg_data["outlier_marginal_rate"]
            if not _is_number(marginal) or marginal < 0 or marginal > 1.0:
                errors.append(f"Invalid DRG outlier_marginal_rate for {code}: {marginal}")
                continue
        try:
            drg_rules[str(code)] = DRGRule(**drg_data)
        except TypeError as exc:
            errors.append(f"Invalid DRG rule schema for {code}: {exc}")
    return drg_rules


def _parse_poc_rules(raw: Any, errors: List[str]) -> List[PercentOfChargesRule]:
    poc_rules: List[PercentOfChargesRule] = []
    if not isinstance(raw, list):
        errors.append("Field 'percent_of_charges_rules' must be a list")
        return poc_rules
    for idx, rule_data in enumerate(raw):
        if not isinstance(rule_data, dict):
            errors.append(f"percent_of_charges_rules[{idx}] must be an object")
            continue
        pct = rule_data.get("percent_allowable")
        if not _is_number(pct) or pct <= 0 or pct > 1.0:
            errors.append(f"Invalid percent_allowable at index {idx}: {pct}")
            continue
        prefix = rule_data.get("revenue_code_prefix")
        if prefix is not None and not isinstance(prefix, str):
            errors.append(f"Invalid revenue_code_prefix at index {idx}: expected string or null, got {type(prefix).__name__}")
            continue
        try:
            poc_rules.append(PercentOfChargesRule(**rule_data))
        except TypeError as exc:
            errors.append(f"Invalid percent_of_charges_rules[{idx}] schema: {exc}")
    return poc_rules


def _parse_mppr_rule(raw: Any, errors: List[str]) -> MPPRRule:
    if raw is None:
        return MPPRRule()
    if not isinstance(raw, dict):
        errors.append("Field 'mppr_rule' must be a mapping")
        return MPPRRule()
    try:
        mppr_rule = MPPRRule(**raw)
    except TypeError as exc:
        errors.append(f"Invalid mppr_rule schema: {exc}")
        return MPPRRule()
    for attr in ("primary_percentage", "secondary_percentage", "tertiary_percentage"):
        val = getattr(mppr_rule, attr)
        if not _is_number(val) or val < 0 or val > 1.0:
            errors.append(f"Invalid mppr_rule.{attr}: {val}")
    return mppr_rule


def _extract_pdf_date_range(full_text: str) -> Optional[Tuple[str, str]]:
    date_range_match = _DATE_RANGE_RE.search(full_text)
    if date_range_match:
        return date_range_match.group(1), date_range_match.group(2)
    year_match = _YEAR_RE.search(full_text)
    if not year_match:
        return None
    year = year_match.group(1)
    return f"{year}-01-01", f"{year}-12-31"


class ContractParser:
    """Parses and normalizes provider contracts, fee schedules, and rate cards."""

    def __init__(self):
        self.contracts: Dict[str, ContractRateCard] = {}
        self.provider_contract_index: Dict[str, str] = {}  # NPI -> Contract ID (last registered)
        self._npi_contract_history: Dict[str, List[str]] = {}
        self._npi_lob_windows: Dict[Tuple[str, LineOfBusiness], List[Tuple[str, date, date]]] = {}

    def parse_file(self, file_path: str) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Parses a contract file (JSON, YAML, or PDF) and validates schema, rates, and dates."""
        path = Path(file_path)
        if path.suffix.lower() == ".pdf":
            if not path.exists():
                return None, [f"Contract file not found: {file_path}"]
            return self.parse_pdf_contract(file_path)

        try:
            data = load_structured_file(path)
        except FileNotFoundError:
            return None, [f"Contract file not found: {file_path}"]
        except Exception as e:
            return None, [f"Failed to parse file syntax: {str(e)}"]

        if not isinstance(data, dict):
            return None, [f"Contract payload must be a JSON/YAML object, got {type(data).__name__}"]

        return self._validate_and_register(data)

    def _check_date_overlaps(
        self,
        contract_id: str,
        lob: LineOfBusiness,
        start_dt: date,
        end_dt: date,
        provider_npis: List[str],
        errors: List[str],
    ) -> None:
        overlaps_by_contract: Dict[str, set] = {}
        for npi in dict.fromkeys(provider_npis):
            for existing_id, ex_start, ex_end in self._npi_lob_windows.get((npi, lob), ()):
                if existing_id != contract_id and start_dt <= ex_end and ex_start <= end_dt:
                    overlaps_by_contract.setdefault(existing_id, set()).add(npi)

        for existing_id, shared_npis in overlaps_by_contract.items():
            existing = self.contracts[existing_id]
            errors.append(
                f"Effective date overlap with contract '{existing_id}' ({existing.effective_start} to "
                f"{existing.effective_end}) for {lob.value} provider NPI(s): {', '.join(sorted(shared_npis))}"
            )

    def _unindex_contract(self, previous: ContractRateCard) -> None:
        """Removes index entries for an overwritten contract_id and restores any fallback NPI owner in O(1)."""
        prev_id = previous.contract_id
        for prev_npi in dict.fromkeys(previous.provider_npi_list):
            key = (prev_npi, previous.line_of_business)
            windows = self._npi_lob_windows.get(key)
            if windows:
                remaining = [w for w in windows if w[0] != prev_id]
                if remaining:
                    self._npi_lob_windows[key] = remaining
                else:
                    del self._npi_lob_windows[key]

            history = self._npi_contract_history.get(prev_npi)
            if history is None:
                continue
            remaining_ids = [cid for cid in history if cid != prev_id]
            if remaining_ids:
                self._npi_contract_history[prev_npi] = remaining_ids
                self.provider_contract_index[prev_npi] = remaining_ids[-1]
            else:
                del self._npi_contract_history[prev_npi]
                self.provider_contract_index.pop(prev_npi, None)

    def _index_contract(self, card: ContractRateCard, start_dt: date, end_dt: date) -> None:
        previous = self.contracts.get(card.contract_id)
        if previous is not None:
            self._unindex_contract(previous)

        self.contracts[card.contract_id] = card
        for npi in dict.fromkeys(card.provider_npi_list):
            self.provider_contract_index[npi] = card.contract_id
            self._npi_contract_history.setdefault(npi, []).append(card.contract_id)
            key = (npi, card.line_of_business)
            self._npi_lob_windows.setdefault(key, []).append((card.contract_id, start_dt, end_dt))

    def _validate_and_register(self, data: Dict[str, Any]) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Validates contract data fail-closed and indexes it only when zero errors occur."""
        errors = [
            f"Missing mandatory field: '{field}'"
            for field in _REQUIRED_CONTRACT_FIELDS
            if field not in data or data[field] in (None, "")
        ]
        if errors:
            return None, errors

        try:
            lob = LineOfBusiness(data["line_of_business"])
        except ValueError:
            return None, [f"Invalid Line of Business: '{data['line_of_business']}'"]

        start_dt = _try_parse_iso_date(data["effective_start"])
        end_dt = _try_parse_iso_date(data["effective_end"])
        if start_dt is None:
            errors.append(f"Invalid effective_start date (expected YYYY-MM-DD): '{data['effective_start']}'")
        if end_dt is None:
            errors.append(f"Invalid effective_end date (expected YYYY-MM-DD): '{data['effective_end']}'")
        if start_dt is not None and end_dt is not None and start_dt > end_dt:
            errors.append(
                f"effective_start '{data['effective_start']}' must be on or before effective_end '{data['effective_end']}'"
            )

        fee_schedule = _parse_rate_map(
            data.get("fee_schedule", {}), "fee_schedule", "CPT/HCPCS", errors, split_invalid_messages=True
        )
        drg_rules = _parse_drg_rules(data.get("drg_rules", {}), errors)
        poc_rules = _parse_poc_rules(data.get("percent_of_charges_rules", []), errors)
        per_diem_rates = _parse_rate_map(
            data.get("per_diem_rates", {}), "per_diem_rates", "per diem rate for revenue code", errors
        )
        mppr_rule = _parse_mppr_rule(data.get("mppr_rule"), errors)

        raw_npis = data.get("provider_npi_list", [])
        if not isinstance(raw_npis, list):
            errors.append("Field 'provider_npi_list' must be a list")
            provider_npis: List[str] = []
        else:
            provider_npis = [str(n) for n in raw_npis]

        raw_clauses = data.get("contract_clauses")
        if raw_clauses is None:
            contract_clauses: Dict[str, str] = {}
        elif not isinstance(raw_clauses, dict):
            errors.append("Field 'contract_clauses' must be a mapping")
            contract_clauses = {}
        else:
            contract_clauses = {str(k): str(v) for k, v in raw_clauses.items()}

        contract_id = str(data["contract_id"])
        if start_dt is not None and end_dt is not None:
            self._check_date_overlaps(contract_id, lob, start_dt, end_dt, provider_npis, errors)

        if errors:
            return None, errors

        card = ContractRateCard(
            contract_id=contract_id,
            contract_name=str(data["contract_name"]),
            line_of_business=lob,
            provider_npi_list=provider_npis,
            effective_start=str(data["effective_start"]),
            effective_end=str(data["effective_end"]),
            fee_schedule=fee_schedule,
            drg_rules=drg_rules,
            percent_of_charges_rules=poc_rules,
            per_diem_rates=per_diem_rates,
            mppr_rule=mppr_rule,
            contract_clauses=contract_clauses,
        )
        self._index_contract(card, start_dt, end_dt)
        return card, []

    def parse_pdf_contract(self, file_path: str) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Extracts contract text and rate schedules from a PDF contract document."""
        import pypdf

        path = Path(file_path)
        # Open PdfReader upfront so unreadable/corrupt PDFs fail closed even with a companion JSON.
        try:
            reader = pypdf.PdfReader(str(path))
        except Exception as e:
            return None, [f"Failed to read PDF file: {str(e)}"]

        json_companion = path.with_suffix(".json")
        if json_companion.exists():
            card, errs = self.parse_file(str(json_companion))
            if card:
                card.contract_clauses["PDF_DOCUMENT_SOURCE"] = path.name
                return card, errs
            return None, errs

        try:
            full_text = extract_pdf_text(reader)
        except Exception as e:
            return None, [f"Failed to read PDF file: {str(e)}"]

        extracted = self._extract_contract_from_pdf_text(full_text, path)
        if extracted is None:
            return None, [
                f"Standalone PDF '{path.name}' lacks structured contract metadata "
                "(Contract Reference and Effective Dates) and has no companion JSON rate card."
            ]
        return self._validate_and_register(extracted)

    def _extract_contract_from_pdf_text(self, full_text: str, path: Path) -> Optional[Dict[str, Any]]:
        """Best-effort structured extraction for standalone contract PDFs."""
        ref_match = _CONTRACT_REF_RE.search(full_text)
        if not ref_match:
            return None

        upper = full_text.upper()
        lob = next(
            (candidate.value for candidate in (LineOfBusiness.MEDICAID, LineOfBusiness.MEDICARE, LineOfBusiness.COMMERCIAL) if candidate.value in upper),
            None,
        )
        if lob is None:
            return None

        date_range = _extract_pdf_date_range(full_text)
        if date_range is None:
            return None
        eff_start, eff_end = date_range

        fee_schedule = {
            code: float(amount.replace(",", ""))
            for code, amount in _FEE_LINE_RE.findall(full_text)
        }

        return {
            "contract_id": ref_match.group(1),
            "contract_name": path.stem.replace("_", " ").title(),
            "line_of_business": lob,
            "provider_npi_list": list(dict.fromkeys(_NPI_RE.findall(full_text))),
            "effective_start": eff_start,
            "effective_end": eff_end,
            "fee_schedule": fee_schedule,
            "contract_clauses": {"PDF_DOCUMENT_SOURCE": path.name},
        }

    def load_directory(self, dir_path: str) -> Dict[str, Any]:
        """Loads and indexes all contract files in a directory."""
        results: Dict[str, Any] = {"loaded": 0, "failed": 0, "contracts": [], "errors": {}}
        if not isinstance(dir_path, str) or not dir_path.strip():
            results["errors"]["dir"] = [f"Directory does not exist: {dir_path!r}"]
            return results
        directory = Path(dir_path)
        if not directory.is_dir():
            results["errors"]["dir"] = [f"Directory does not exist: {dir_path}"]
            return results

        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if not entry.is_file() or entry.suffix.lower() not in STRUCTURED_EXTENSIONS:
                continue
            contract, errs = self.parse_file(str(entry))
            if contract:
                results["loaded"] += 1
                results["contracts"].append(contract.contract_id)
            else:
                results["failed"] += 1
                results["errors"][entry.name] = errs

        return results

    def get_contract_by_id(self, contract_id: str) -> Optional[ContractRateCard]:
        return self.contracts.get(contract_id)

    def get_contract_for_provider(self, provider_npi: str, lob: Optional[LineOfBusiness] = None) -> Optional[ContractRateCard]:
        """Resolves active contract for provider NPI and optional line of business."""
        if lob is not None:
            windows = self._npi_lob_windows.get((provider_npi, lob))
            contract_id = windows[-1][0] if windows else None
        else:
            contract_id = self.provider_contract_index.get(provider_npi)
        return self.contracts.get(contract_id) if contract_id is not None else None

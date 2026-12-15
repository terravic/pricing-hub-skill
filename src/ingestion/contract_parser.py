"""Contract and Rate Card Ingestion Parser."""

from datetime import date
import json
import os
import re
from typing import Dict, List, Any, Tuple, Optional
import yaml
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
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_iso_date(value: Any) -> Optional[date]:
    # Guard length because Python 3.11+ date.fromisoformat accepts compact YYYYMMDD.
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_fee_schedule(raw: Any, errors: List[str]) -> Dict[str, float]:
    fee_schedule: Dict[str, float] = {}
    if not isinstance(raw, dict):
        errors.append("Field 'fee_schedule' must be a mapping")
        return fee_schedule
    for code, rate in raw.items():
        if not _is_number(rate):
            errors.append(f"Non-numeric rate encountered for CPT/HCPCS {code}: {rate}")
        elif rate < 0:
            errors.append(f"Negative rate encountered for CPT/HCPCS {code}: {rate}")
        else:
            fee_schedule[str(code)] = float(rate)
    return fee_schedule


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
        try:
            poc_rules.append(PercentOfChargesRule(**rule_data))
        except TypeError as exc:
            errors.append(f"Invalid percent_of_charges_rules[{idx}] schema: {exc}")
    return poc_rules


def _parse_per_diem_rates(raw: Any, errors: List[str]) -> Dict[str, float]:
    per_diem_rates: Dict[str, float] = {}
    if not isinstance(raw, dict):
        errors.append("Field 'per_diem_rates' must be a mapping")
        return per_diem_rates
    for rev_code, rate in raw.items():
        if not _is_number(rate) or rate < 0:
            errors.append(f"Invalid per diem rate for revenue code {rev_code}: {rate}")
        else:
            per_diem_rates[str(rev_code)] = float(rate)
    return per_diem_rates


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


class ContractParser:
    """Parses and normalizes provider contracts, fee schedules, and rate cards."""

    def __init__(self):
        self.contracts: Dict[str, ContractRateCard] = {}
        self.provider_contract_index: Dict[str, str] = {}  # NPI -> Contract ID (last registered)
        self._npi_lob_windows: Dict[Tuple[str, LineOfBusiness], List[Tuple[str, date, date]]] = {}

    def parse_file(self, file_path: str) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Parses a contract file (JSON, YAML, or PDF) and validates schema, rates, and dates."""
        if not os.path.exists(file_path):
            return None, [f"Contract file not found: {file_path}"]

        try:
            lower = file_path.lower()
            if lower.endswith(".pdf"):
                return self.parse_pdf_contract(file_path)
            with open(file_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) if lower.endswith((".yaml", ".yml")) else json.load(f)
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
        """Removes index entries for an overwritten contract_id and restores any fallback NPI owner."""
        for prev_npi in dict.fromkeys(previous.provider_npi_list):
            key = (prev_npi, previous.line_of_business)
            windows = self._npi_lob_windows.get(key)
            if windows:
                remaining = [w for w in windows if w[0] != previous.contract_id]
                if remaining:
                    self._npi_lob_windows[key] = remaining
                else:
                    del self._npi_lob_windows[key]
            if self.provider_contract_index.get(prev_npi) == previous.contract_id:
                fallback_id = next(
                    (
                        c.contract_id
                        for c in reversed(self.contracts.values())
                        if c.contract_id != previous.contract_id and prev_npi in c.provider_npi_list
                    ),
                    None,
                )
                if fallback_id is not None:
                    self.provider_contract_index[prev_npi] = fallback_id
                else:
                    del self.provider_contract_index[prev_npi]

    def _index_contract(self, card: ContractRateCard, start_dt: date, end_dt: date) -> None:
        previous = self.contracts.get(card.contract_id)
        if previous is not None:
            self._unindex_contract(previous)

        self.contracts[card.contract_id] = card
        for npi in dict.fromkeys(card.provider_npi_list):
            self.provider_contract_index[npi] = card.contract_id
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

        start_dt = _parse_iso_date(data["effective_start"])
        end_dt = _parse_iso_date(data["effective_end"])
        if start_dt is None:
            errors.append(f"Invalid effective_start date (expected YYYY-MM-DD): '{data['effective_start']}'")
        if end_dt is None:
            errors.append(f"Invalid effective_end date (expected YYYY-MM-DD): '{data['effective_end']}'")
        if start_dt is not None and end_dt is not None and start_dt > end_dt:
            errors.append(
                f"effective_start '{data['effective_start']}' must be on or before effective_end '{data['effective_end']}'"
            )

        fee_schedule = _parse_fee_schedule(data.get("fee_schedule", {}), errors)
        drg_rules = _parse_drg_rules(data.get("drg_rules", {}), errors)
        poc_rules = _parse_poc_rules(data.get("percent_of_charges_rules", []), errors)
        per_diem_rates = _parse_per_diem_rates(data.get("per_diem_rates", {}), errors)
        mppr_rule = _parse_mppr_rule(data.get("mppr_rule"), errors)

        raw_npis = data.get("provider_npi_list", [])
        if not isinstance(raw_npis, list):
            errors.append("Field 'provider_npi_list' must be a list")
            provider_npis: List[str] = []
        else:
            provider_npis = [str(n) for n in raw_npis]

        contract_id = str(data["contract_id"])
        if start_dt is not None and end_dt is not None:
            self._check_date_overlaps(contract_id, lob, start_dt, end_dt, provider_npis, errors)

        # Fail closed: never register invalid contracts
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
            contract_clauses=data.get("contract_clauses", {}),
        )
        self._index_contract(card, start_dt, end_dt)
        return card, []

    def parse_pdf_contract(self, file_path: str) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Extracts contract text and rate schedules from a PDF contract document."""
        import pypdf

        # Open PdfReader upfront so unreadable/corrupt PDFs fail closed even with a companion JSON.
        try:
            reader = pypdf.PdfReader(file_path)
        except Exception as e:
            return None, [f"Failed to read PDF file: {str(e)}"]

        base, _ = os.path.splitext(file_path)
        json_companion = f"{base}.json"
        if os.path.exists(json_companion):
            card, errs = self.parse_file(json_companion)
            if card:
                card.contract_clauses["PDF_DOCUMENT_SOURCE"] = os.path.basename(file_path)
                return card, errs
            return None, errs

        try:
            full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:
            return None, [f"Failed to read PDF file: {str(e)}"]

        extracted = self._extract_contract_from_pdf_text(full_text, file_path)
        if extracted is None:
            return None, [
                f"Standalone PDF '{os.path.basename(file_path)}' lacks structured contract metadata "
                "(Contract Reference and Effective Dates) and has no companion JSON rate card."
            ]
        return self._validate_and_register(extracted)

    def _extract_contract_from_pdf_text(self, full_text: str, file_path: str) -> Optional[Dict[str, Any]]:
        """Best-effort structured extraction for standalone contract PDFs."""
        ref_match = _CONTRACT_REF_RE.search(full_text)
        if not ref_match:
            return None

        contract_id = ref_match.group(1)
        upper = full_text.upper()
        if "MEDICAID" in upper:
            lob = LineOfBusiness.MEDICAID.value
        elif "MEDICARE" in upper:
            lob = LineOfBusiness.MEDICARE.value
        elif "COMMERCIAL" in upper:
            lob = LineOfBusiness.COMMERCIAL.value
        else:
            return None

        date_range_match = _DATE_RANGE_RE.search(full_text)
        if date_range_match:
            eff_start, eff_end = date_range_match.group(1), date_range_match.group(2)
        else:
            year_match = _YEAR_RE.search(full_text)
            if not year_match:
                return None
            eff_start, eff_end = f"{year_match.group(1)}-01-01", f"{year_match.group(1)}-12-31"

        npis = _NPI_RE.findall(full_text)
        fee_schedule = {
            code: float(amount.replace(",", ""))
            for code, amount in _FEE_LINE_RE.findall(full_text)
        }

        return {
            "contract_id": contract_id,
            "contract_name": os.path.splitext(os.path.basename(file_path))[0].replace("_", " ").title(),
            "line_of_business": lob,
            "provider_npi_list": list(dict.fromkeys(npis)),
            "effective_start": eff_start,
            "effective_end": eff_end,
            "fee_schedule": fee_schedule,
            "contract_clauses": {"PDF_DOCUMENT_SOURCE": os.path.basename(file_path)},
        }

    def load_directory(self, dir_path: str) -> Dict[str, Any]:
        """Loads and indexes all contract files in a directory."""
        results = {"loaded": 0, "failed": 0, "contracts": [], "errors": {}}
        if not os.path.exists(dir_path):
            results["errors"]["dir"] = [f"Directory does not exist: {dir_path}"]
            return results

        for filename in sorted(os.listdir(dir_path)):
            if not filename.lower().endswith((".json", ".yaml", ".yml")):
                continue
            filepath = os.path.join(dir_path, filename)
            contract, errs = self.parse_file(filepath)
            if contract:
                results["loaded"] += 1
                results["contracts"].append(contract.contract_id)
            else:
                results["failed"] += 1
                results["errors"][filename] = errs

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

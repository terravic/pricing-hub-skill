"""Contract and Rate Card Ingestion Parser."""

from datetime import date
import json
import os
import re
from typing import Dict, List, Any, Tuple, Optional
import yaml
from src.models.contract_models import ContractRateCard, DRGRule, PercentOfChargesRule, MPPRRule
from src.models.claim_models import LineOfBusiness


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_iso_date(value: Any) -> Optional[date]:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


class ContractParser:
    """Parses and normalizes provider contracts, fee schedules, and rate cards."""

    def __init__(self):
        self.contracts: Dict[str, ContractRateCard] = {}
        self.provider_contract_index: Dict[str, str] = {}  # NPI -> Contract ID

    def parse_file(self, file_path: str) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Parses a contract file (JSON, YAML, or PDF) and validates schema, rates, and dates."""
        errors: List[str] = []
        if not os.path.exists(file_path):
            return None, [f"Contract file not found: {file_path}"]

        try:
            if file_path.lower().endswith(".pdf"):
                return self.parse_pdf_contract(file_path)
            if file_path.lower().endswith((".yaml", ".yml")):
                with open(file_path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)
            else:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
        except Exception as e:
            return None, [f"Failed to parse file syntax: {str(e)}"]

        if not isinstance(data, dict):
            return None, [f"Contract payload must be a JSON/YAML object, got {type(data).__name__}"]

        return self._validate_and_register(data)

    def _validate_and_register(self, data: Dict[str, Any]) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Validates contract data fail-closed and indexes it only when zero errors occur."""
        errors: List[str] = []

        required_fields = ["contract_id", "contract_name", "line_of_business", "effective_start", "effective_end"]
        for field in required_fields:
            if field not in data or data[field] in (None, ""):
                errors.append(f"Missing mandatory field: '{field}'")

        if errors:
            return None, errors

        try:
            lob = LineOfBusiness(data["line_of_business"])
        except ValueError:
            return None, [f"Invalid Line of Business: '{data['line_of_business']}'"]

        # Validate effective date window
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

        # Validate fee schedule rates
        raw_fee_schedule = data.get("fee_schedule", {})
        fee_schedule: Dict[str, float] = {}
        if not isinstance(raw_fee_schedule, dict):
            errors.append("Field 'fee_schedule' must be a mapping")
        else:
            for code, rate in raw_fee_schedule.items():
                if not _is_number(rate):
                    errors.append(f"Non-numeric rate encountered for CPT/HCPCS {code}: {rate}")
                elif rate < 0:
                    errors.append(f"Negative rate encountered for CPT/HCPCS {code}: {rate}")
                else:
                    fee_schedule[str(code)] = float(rate)

        # Validate DRG rules
        raw_drg_rules = data.get("drg_rules", {})
        drg_rules: Dict[str, DRGRule] = {}
        if not isinstance(raw_drg_rules, dict):
            errors.append("Field 'drg_rules' must be a mapping")
        else:
            for code, drg_data in raw_drg_rules.items():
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

        # Validate Percent of Charges rules
        raw_poc_rules = data.get("percent_of_charges_rules", [])
        poc_rules: List[PercentOfChargesRule] = []
        if not isinstance(raw_poc_rules, list):
            errors.append("Field 'percent_of_charges_rules' must be a list")
        else:
            for idx, rule_data in enumerate(raw_poc_rules):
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

        # Validate Per Diem rates
        raw_per_diem = data.get("per_diem_rates", {})
        per_diem_rates: Dict[str, float] = {}
        if not isinstance(raw_per_diem, dict):
            errors.append("Field 'per_diem_rates' must be a mapping")
        else:
            for rev_code, rate in raw_per_diem.items():
                if not _is_number(rate) or rate < 0:
                    errors.append(f"Invalid per diem rate for revenue code {rev_code}: {rate}")
                else:
                    per_diem_rates[str(rev_code)] = float(rate)

        # Parse & validate MPPR rule
        raw_mppr = data.get("mppr_rule")
        mppr_rule = MPPRRule()
        if raw_mppr is not None:
            if not isinstance(raw_mppr, dict):
                errors.append("Field 'mppr_rule' must be a mapping")
            else:
                try:
                    mppr_rule = MPPRRule(**raw_mppr)
                    for attr in ("primary_percentage", "secondary_percentage", "tertiary_percentage"):
                        val = getattr(mppr_rule, attr)
                        if not _is_number(val) or val < 0 or val > 1.0:
                            errors.append(f"Invalid mppr_rule.{attr}: {val}")
                except TypeError as exc:
                    errors.append(f"Invalid mppr_rule schema: {exc}")

        # Validate provider NPI list and date-window overlap against existing contracts
        provider_npis = data.get("provider_npi_list", [])
        if not isinstance(provider_npis, list):
            errors.append("Field 'provider_npi_list' must be a list")
            provider_npis = []

        contract_id = str(data["contract_id"])
        if start_dt is not None and end_dt is not None:
            for existing_id, existing in self.contracts.items():
                if existing_id == contract_id or existing.line_of_business != lob:
                    continue
                ex_start = _parse_iso_date(existing.effective_start)
                ex_end = _parse_iso_date(existing.effective_end)
                if ex_start is None or ex_end is None:
                    continue
                if start_dt <= ex_end and ex_start <= end_dt:
                    shared_npis = sorted(set(provider_npis) & set(existing.provider_npi_list))
                    if shared_npis:
                        errors.append(
                            f"Effective date overlap with contract '{existing_id}' ({existing.effective_start} to "
                            f"{existing.effective_end}) for {lob.value} provider NPI(s): {', '.join(shared_npis)}"
                        )

        # Fail closed: never register invalid contracts
        if errors:
            return None, errors

        card = ContractRateCard(
            contract_id=contract_id,
            contract_name=str(data["contract_name"]),
            line_of_business=lob,
            provider_npi_list=[str(n) for n in provider_npis],
            effective_start=str(data["effective_start"]),
            effective_end=str(data["effective_end"]),
            fee_schedule=fee_schedule,
            drg_rules=drg_rules,
            percent_of_charges_rules=poc_rules,
            per_diem_rates=per_diem_rates,
            mppr_rule=mppr_rule,
            contract_clauses=data.get("contract_clauses", {}),
        )

        self.contracts[card.contract_id] = card
        for npi in card.provider_npi_list:
            self.provider_contract_index[npi] = card.contract_id

        return card, []

    def parse_pdf_contract(self, file_path: str) -> Tuple[Optional[ContractRateCard], List[str]]:
        """Extracts contract text and rate schedules from a PDF contract document."""
        import pypdf

        try:
            reader = pypdf.PdfReader(file_path)
            full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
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

        # Standalone PDF extraction when no companion JSON exists
        extracted = self._extract_contract_from_pdf_text(full_text, file_path)
        if extracted is None:
            return None, [
                f"Standalone PDF '{os.path.basename(file_path)}' lacks structured contract metadata "
                "(Contract Reference and Effective Dates) and has no companion JSON rate card."
            ]
        return self._validate_and_register(extracted)

    def _extract_contract_from_pdf_text(self, full_text: str, file_path: str) -> Optional[Dict[str, Any]]:
        """Best-effort structured extraction for standalone contract PDFs."""
        ref_match = re.search(r"Contract\s+Reference:\s*([A-Z0-9_-]+)", full_text)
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

        year_match = re.search(r"(\d{4}-\d{2}-\d{2})\s+(?:to|through)\s+(\d{4}-\d{2}-\d{2})", full_text)
        if year_match:
            eff_start, eff_end = year_match.group(1), year_match.group(2)
        else:
            yr = re.search(r"\b(20\d{2})\b", full_text)
            if not yr:
                return None
            eff_start, eff_end = f"{yr.group(1)}-01-01", f"{yr.group(1)}-12-31"

        npis = re.findall(r"\b\d{10}\b", full_text)
        fee_schedule: Dict[str, float] = {}
        for code, amount in re.findall(r"\b(\d{5}(?:-(?:26|TC))?)\b[^\n$]*\$([\d,]+\.\d{2})", full_text):
            fee_schedule[code] = float(amount.replace(",", ""))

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
            if filename.lower().endswith((".json", ".yaml", ".yml")):
                filepath = os.path.join(dir_path, filename)
                contract, errs = self.parse_file(filepath)
                if contract and not errs:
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
        contract_id = self.provider_contract_index.get(provider_npi)
        if contract_id:
            contract = self.contracts.get(contract_id)
            if contract is not None and (lob is None or contract.line_of_business == lob):
                return contract

        for c in self.contracts.values():
            if provider_npi in c.provider_npi_list:
                if lob is None or c.line_of_business == lob:
                    return c
        return None

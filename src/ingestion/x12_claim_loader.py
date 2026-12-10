"""Claim Ingestion Loader with X12 Interoperability and Scope Enforcement Gate."""

import json
import os
from typing import Dict, List, Any, Tuple, Optional
from src.models.claim_models import (
    Claim,
    ClaimLine,
    ClaimType,
    LineOfBusiness,
    validate_claim_scope,
)


def _format_x12_date(raw: str) -> Optional[str]:
    """Formats YYYYMMDD (or RD8 YYYYMMDD-YYYYMMDD start) into YYYY-MM-DD."""
    token = raw.split("-")[0].strip()
    if len(token) == 8 and token.isdigit():
        return f"{token[:4]}-{token[4:6]}-{token[6:]}"
    return None


def _infer_lob_from_text(text: str) -> Optional[LineOfBusiness]:
    """Infers LOB checking MEDICAID/MCD before MEDICARE/MED to avoid substring collisions."""
    upper = text.upper()
    if "MEDICAID" in upper or "MCD" in upper:
        return LineOfBusiness.MEDICAID
    if "MEDICARE" in upper or "MED" in upper:
        return LineOfBusiness.MEDICARE
    if "COMMERCIAL" in upper or "COMM" in upper:
        return LineOfBusiness.COMMERCIAL
    return None


class X12ClaimLoader:
    """Loads claims from direct JSON or from x12-to-json-parser output structures,
    enforcing scope constraints (Commercial, Medicare, Medicaid / Professional & Facility).
    Excludes Vision, Dental, Pharmacy.
    """

    def __init__(self):
        self.scope_rejected_claims: List[Dict[str, Any]] = []

    def _record_scope_rejection(self, claim: Claim, reason: str) -> None:
        self.scope_rejected_claims.append({
            "claim_id": claim.claim_id,
            "claim_type": claim.claim_type.value,
            "line_of_business": claim.line_of_business.value,
            "rejection_reason": reason,
        })

    def load_claim_from_dict(self, data: Dict[str, Any]) -> Tuple[Optional[Claim], Optional[str]]:
        """Parses a dictionary into a Claim object and runs scope validation."""
        if not isinstance(data, dict):
            raise ValueError(f"Claim payload must be a JSON object, got {type(data).__name__}")

        if "interchange" in data or "functional_groups" in data or "loop_2300" in data:
            claim = self._parse_x12_json_loops(data)
        else:
            claim = Claim.from_dict(data)

        is_valid, reason = validate_claim_scope(claim)
        if not is_valid:
            self._record_scope_rejection(claim, reason or "Out of scope")
            return None, reason

        return claim, None

    def load_claims_file(self, file_path: str) -> Tuple[List[Claim], List[Dict[str, Any]], List[str]]:
        """Loads a claims JSON or raw X12 file containing one or more claims.
        Returns: (valid_claims, rejected_claims, errors)
        """
        valid_claims: List[Claim] = []
        rejected: List[Dict[str, Any]] = []
        errors: List[str] = []

        if not os.path.exists(file_path):
            return [], [], [f"Claim file not found: {file_path}"]

        if file_path.lower().endswith((".x12", ".edi")):
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    raw_text = f.read()
                raw_claims = self._parse_raw_x12_text(raw_text)
                for c in raw_claims:
                    is_valid, reason = validate_claim_scope(c)
                    if is_valid:
                        valid_claims.append(c)
                    else:
                        self._record_scope_rejection(c, reason or "Out of scope")
                        rejected.append({
                            "claim_id": c.claim_id,
                            "reason": reason,
                        })
                return valid_claims, rejected, errors
            except Exception as e:
                return [], [], [f"Failed to parse raw X12 file: {str(e)}"]

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = json.load(f)
        except Exception as e:
            return [], [], [f"Failed to read claim JSON: {str(e)}"]

        if isinstance(content, dict):
            content = [content]
        elif not isinstance(content, list):
            return [], [], [f"Claims JSON must be an object or array, got {type(content).__name__}"]

        for idx, item in enumerate(content):
            if not isinstance(item, dict):
                errors.append(f"Item {idx} must be a JSON object, got {type(item).__name__}")
                continue
            try:
                claim, err = self.load_claim_from_dict(item)
                if claim:
                    valid_claims.append(claim)
                else:
                    rejected.append({
                        "claim_id": item.get("claim_id", "UNKNOWN"),
                        "reason": err,
                    })
            except Exception as e:
                errors.append(f"Failed to parse claim {item.get('claim_id', f'index-{idx}')}: {str(e)}")

        return valid_claims, rejected, errors

    def _parse_x12_json_loops(self, x12_data: Dict[str, Any]) -> Claim:
        """Transforms x12-to-json-parser hierarchical loop segments into normalized Claim."""
        l2300 = x12_data.get("loop_2300", {})
        if not isinstance(l2300, dict):
            raise ValueError("loop_2300 must be a JSON object")

        claim_id = l2300.get("claim_id") or l2300.get("clm_01", "CLM-X12-001")
        total_billed = float(l2300.get("total_charge_amount") or l2300.get("clm_02", 0.0))

        # Fail closed on unrecognized claim_type
        claim_type_raw = str(x12_data.get("claim_type", "")).strip().upper()
        if not claim_type_raw:
            fg_versions = " ".join(
                str(fg.get("version", "")) for fg in x12_data.get("functional_groups", []) if isinstance(fg, dict)
            )
            if "X223" in fg_versions:
                claim_type = ClaimType.FACILITY
            elif "X224" in fg_versions:
                claim_type = ClaimType.DENTAL
            elif "X222" in fg_versions:
                claim_type = ClaimType.PROFESSIONAL
            else:
                raise ValueError("Missing 'claim_type' and unable to infer from functional_groups version.")
        elif "FACILITY" in claim_type_raw or "837I" in claim_type_raw:
            claim_type = ClaimType.FACILITY
        elif "PROFESSIONAL" in claim_type_raw or "837P" in claim_type_raw:
            claim_type = ClaimType.PROFESSIONAL
        elif "DENTAL" in claim_type_raw or "837D" in claim_type_raw:
            claim_type = ClaimType.DENTAL
        elif "PHARMACY" in claim_type_raw or "NCPDP" in claim_type_raw:
            claim_type = ClaimType.PHARMACY
        elif "VISION" in claim_type_raw:
            claim_type = ClaimType.VISION
        else:
            raise ValueError(f"Unsupported claim_type: '{claim_type_raw}'")

        # Fail closed on unrecognized line_of_business
        if "line_of_business" not in x12_data or not x12_data["line_of_business"]:
            raise ValueError("Missing mandatory 'line_of_business' field in X12 loop payload.")
        lob_raw = str(x12_data["line_of_business"]).strip().upper()
        try:
            lob = LineOfBusiness(lob_raw)
        except ValueError as exc:
            raise ValueError(f"Unsupported line_of_business: '{lob_raw}'") from exc

        member_id = x12_data.get("member_id") or x12_data.get("loop_2010ba", {}).get("subscriber_id", "MEM-000")
        billing_npi = x12_data.get("billing_provider_npi") or x12_data.get("loop_2010aa", {}).get("npi", "0000000000")
        rendering_npi = x12_data.get("rendering_provider_npi") or billing_npi
        principal_diag = l2300.get("principal_diagnosis", "R05.9")

        lines: List[ClaimLine] = []
        l2400_list = x12_data.get("loop_2400", [])
        for idx, l2400 in enumerate(l2400_list, start=1):
            sv1 = l2400.get("sv1", {})
            sv2 = l2400.get("sv2", {})
            proc = sv1.get("procedure_code") or sv2.get("procedure_code") or "99214"
            billed = float(sv1.get("charge_amount") or sv2.get("charge_amount") or 0.0)
            units = float(sv1.get("units") or sv2.get("units") or 1.0)
            rev_code = sv2.get("revenue_code")
            modifiers = sv1.get("modifiers") or []

            lines.append(ClaimLine(
                line_number=idx,
                procedure_code=proc,
                billed_amount=billed,
                units=units,
                revenue_code=rev_code,
                modifiers=modifiers,
                service_date=l2400.get("service_date", "2026-01-15"),
            ))

        return Claim(
            claim_id=claim_id,
            claim_type=claim_type,
            line_of_business=lob,
            member_id=member_id,
            billing_provider_npi=billing_npi,
            rendering_provider_npi=rendering_npi,
            principal_diagnosis=principal_diag,
            lines=lines,
            total_billed_amount=total_billed,
            filing_date=x12_data.get("filing_date", "2026-02-01"),
        )

    def _parse_raw_x12_text(self, raw_text: str) -> List[Claim]:
        """Parses raw ANSI ASC X12 837 EDI format string into one or more Claim objects."""
        claims: List[Claim] = []
        raw_text = raw_text.strip()
        if not raw_text:
            return claims

        seg_delim = "~" if "~" in raw_text else "\n"
        segments = [s.strip() for s in raw_text.split(seg_delim) if s.strip()]
        elem_delim = "*"

        # Transaction/envelope-level context
        claim_type = ClaimType.PROFESSIONAL
        lob = LineOfBusiness.COMMERCIAL
        member_id = "MEM-UNKNOWN"
        billing_npi = "0000000000"
        rendering_npi = "0000000000"
        filing_date = "2026-02-01"

        # Claim-level mutable state
        in_claim = False
        claim_id = "CLM-X12-RAW"
        claim_type_override: Optional[ClaimType] = None
        principal_diag = "R05.9"
        secondary_diags: List[str] = []
        drg_code: Optional[str] = None
        total_billed = 0.0
        admission_date: Optional[str] = None
        discharge_date: Optional[str] = None
        claim_service_date = "2026-01-15"
        lines: List[ClaimLine] = []

        def flush_claim() -> None:
            nonlocal in_claim, claim_id, claim_type_override, principal_diag
            nonlocal secondary_diags, drg_code, total_billed
            nonlocal admission_date, discharge_date, claim_service_date, lines
            if not in_claim and not lines:
                return
            claims.append(Claim(
                claim_id=claim_id,
                claim_type=claim_type_override or claim_type,
                line_of_business=lob,
                member_id=member_id,
                billing_provider_npi=billing_npi,
                rendering_provider_npi=rendering_npi,
                principal_diagnosis=principal_diag,
                secondary_diagnoses=list(secondary_diags),
                lines=list(lines),
                total_billed_amount=total_billed,
                admission_date=admission_date,
                discharge_date=discharge_date,
                filing_date=filing_date,
                metadata={"drg_code": drg_code} if drg_code else {},
            ))
            in_claim = False
            claim_id = "CLM-X12-RAW"
            claim_type_override = None
            principal_diag = "R05.9"
            secondary_diags = []
            drg_code = None
            total_billed = 0.0
            admission_date = None
            discharge_date = None
            claim_service_date = "2026-01-15"
            lines = []

        for seg in segments:
            parts = seg.split(elem_delim)
            tag = parts[0].upper()

            if tag == "ST":
                flush_claim()
                version = parts[3] if len(parts) > 3 else ""
                if "X223" in version:
                    claim_type = ClaimType.FACILITY
                elif "X224" in version:
                    claim_type = ClaimType.DENTAL
                elif "X222" in version:
                    claim_type = ClaimType.PROFESSIONAL

            elif tag == "SE":
                flush_claim()

            elif tag == "BHT":
                if len(parts) > 4 and parts[4]:
                    parsed_filing = _format_x12_date(parts[4])
                    if parsed_filing:
                        filing_date = parsed_filing

            elif tag == "HL":
                flush_claim()

            elif tag == "NM1":
                role = parts[1] if len(parts) > 1 else ""
                if role in ("41", "40", "IL"):
                    flush_claim()
                if role == "41":  # Billing provider
                    if len(parts) > 9 and parts[9]:
                        billing_npi = parts[9]
                        rendering_npi = billing_npi
                elif role == "40":  # Receiver / Payer
                    payer_name = parts[3] if len(parts) > 3 else ""
                    inferred = _infer_lob_from_text(payer_name)
                    if inferred is not None:
                        lob = inferred
                elif role == "IL":  # Subscriber / Member
                    if len(parts) > 9 and parts[9]:
                        member_id = parts[9]
                        inferred = _infer_lob_from_text(member_id)
                        if inferred is not None:
                            lob = inferred

            elif tag == "CLM":
                flush_claim()
                in_claim = True
                if len(parts) > 1 and parts[1]:
                    claim_id = parts[1]
                if len(parts) > 2:
                    try:
                        total_billed = float(parts[2])
                    except ValueError:
                        total_billed = 0.0

            elif tag == "HI":
                for diag_elem in parts[1:]:
                    if ":" in diag_elem:
                        qual, code = diag_elem.split(":", 1)
                        qual = qual.upper()
                        if qual in ("BK", "ABK"):
                            principal_diag = code
                        elif qual in ("BF", "ABF"):
                            secondary_diags.append(code)
                        elif qual == "DR":
                            drg_code = code

            elif tag == "DTP":
                qual = parts[1] if len(parts) > 1 else ""
                if len(parts) > 3 and parts[3]:
                    parsed_dt = _format_x12_date(parts[3])
                    if parsed_dt:
                        if qual == "472":
                            if lines:
                                lines[-1].service_date = parsed_dt
                            else:
                                claim_service_date = parsed_dt
                        elif qual == "435":
                            admission_date = parsed_dt
                            claim_service_date = parsed_dt
                        elif qual == "096":
                            discharge_date = parsed_dt

            elif tag == "SV1":
                in_claim = True
                comp = parts[1].split(":") if len(parts) > 1 else []
                proc = comp[1] if len(comp) > 1 else "99214"
                mods = [m for m in comp[2:] if m] if len(comp) > 2 else []
                charge = float(parts[2]) if len(parts) > 2 and parts[2] else 0.0
                units = float(parts[4]) if len(parts) > 4 and parts[4] else 1.0

                lines.append(ClaimLine(
                    line_number=len(lines) + 1,
                    procedure_code=proc,
                    billed_amount=charge,
                    units=units,
                    modifiers=mods,
                    service_date=claim_service_date,
                ))

            elif tag == "SV2":
                in_claim = True
                rev_code = parts[1] if len(parts) > 1 else "0110"
                comp = parts[2].split(":") if len(parts) > 2 else []
                proc = comp[1] if len(comp) > 1 else "0001"
                charge = float(parts[3]) if len(parts) > 3 and parts[3] else 0.0
                units = float(parts[5]) if len(parts) > 5 and parts[5] else 1.0

                lines.append(ClaimLine(
                    line_number=len(lines) + 1,
                    procedure_code=proc,
                    billed_amount=charge,
                    units=units,
                    revenue_code=rev_code,
                    drg_code=drg_code,
                    service_date=claim_service_date,
                ))

            elif tag == "SV3":
                in_claim = True
                claim_type_override = ClaimType.DENTAL
                comp = parts[1].split(":") if len(parts) > 1 else []
                proc = comp[1] if len(comp) > 1 else "D0120"
                charge = float(parts[2]) if len(parts) > 2 and parts[2] else 0.0
                lines.append(ClaimLine(
                    line_number=len(lines) + 1,
                    procedure_code=proc,
                    billed_amount=charge,
                    units=1.0,
                    service_date=claim_service_date,
                ))

        flush_claim()
        return claims

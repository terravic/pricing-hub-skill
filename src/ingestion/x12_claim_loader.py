"""Claim Ingestion Loader with X12 Interoperability and Scope Enforcement Gate."""

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Any, Tuple, Optional
from src.config import X12_EXTENSIONS
from src.models.claim_models import (
    Claim,
    ClaimLine,
    ClaimType,
    LineOfBusiness,
    validate_claim_scope,
)

_X12_VERSION_TO_CLAIM_TYPE: Tuple[Tuple[str, ClaimType], ...] = (
    ("X223", ClaimType.FACILITY),
    ("X224", ClaimType.DENTAL),
    ("X222", ClaimType.PROFESSIONAL),
)

_CLAIM_TYPE_PATTERNS: Tuple[Tuple[Tuple[str, ...], ClaimType], ...] = (
    (("FACILITY", "837I"), ClaimType.FACILITY),
    (("PROFESSIONAL", "837P"), ClaimType.PROFESSIONAL),
    (("DENTAL", "837D"), ClaimType.DENTAL),
    (("PHARMACY", "NCPDP"), ClaimType.PHARMACY),
    (("VISION",), ClaimType.VISION),
)

_NM1_BILLING_PROVIDER = "41"
_NM1_RECEIVER_PAYER = "40"
_NM1_SUBSCRIBER = "IL"
_NM1_FLUSH_ROLES = frozenset({_NM1_BILLING_PROVIDER, _NM1_RECEIVER_PAYER, _NM1_SUBSCRIBER})
_FLUSH_TAGS = frozenset({"ST", "SE", "HL", "CLM"})

_HI_PRINCIPAL_QUALS = frozenset({"BK", "ABK"})
_HI_SECONDARY_QUALS = frozenset({"BF", "ABF"})
_HI_DRG_QUAL = "DR"

_DTP_SERVICE_DATE = "472"
_DTP_ADMISSION_DATE = "435"
_DTP_DISCHARGE_DATE = "096"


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


def _claim_type_from_version(version_text: str) -> Optional[ClaimType]:
    for token, claim_type in _X12_VERSION_TO_CLAIM_TYPE:
        if token in version_text:
            return claim_type
    return None


def _resolve_x12_json_claim_type(x12_data: Dict[str, Any]) -> ClaimType:
    claim_type_raw = str(x12_data.get("claim_type", "")).strip().upper()
    if not claim_type_raw:
        fg_versions = " ".join(
            str(fg.get("version", "")) for fg in x12_data.get("functional_groups", []) if isinstance(fg, dict)
        )
        inferred = _claim_type_from_version(fg_versions)
        if inferred is None:
            raise ValueError("Missing 'claim_type' and unable to infer from functional_groups version.")
        return inferred

    for tokens, ctype in _CLAIM_TYPE_PATTERNS:
        if any(tok in claim_type_raw for tok in tokens):
            return ctype
    raise ValueError(f"Unsupported claim_type: '{claim_type_raw}'")


def _part(parts: List[str], idx: int, default: str = "") -> str:
    return parts[idx] if len(parts) > idx else default


def _float_part(parts: List[str], idx: int, default: float = 0.0) -> float:
    if len(parts) <= idx or not parts[idx]:
        return default
    try:
        val = float(parts[idx])
        return val if math.isfinite(val) else default
    except ValueError:
        return default


def _first_not_none(*values: Any, default: Any = None) -> Any:
    for val in values:
        if val is not None:
            return val
    return default


def _detect_segment_delimiter(chunk: str) -> Optional[str]:
    if "~" in chunk:
        return "~"
    if "\n" in chunk:
        return "\n"
    return None


def _iter_x12_file_segments(file_path: str, chunk_size: int = 65536) -> Iterator[str]:
    """Streams X12 segments from disk in O(n) time without loading multi-copy buffers into RAM."""
    with open(file_path, "r", encoding="utf-8-sig", errors="ignore") as f:
        seg_delim: Optional[str] = None
        pending: List[str] = []
        while (chunk := f.read(chunk_size)):
            pending.append(chunk)
            if seg_delim is None:
                seg_delim = _detect_segment_delimiter(chunk)
            if seg_delim is None or seg_delim not in chunk:
                continue
            parts = "".join(pending).split(seg_delim)
            tail = parts.pop()
            pending = [tail] if tail else []
            for seg in parts:
                if (stripped := seg.strip()):
                    yield stripped
        if (tail := "".join(pending).strip()):
            yield tail


def _extract_raw_claim_id(item: Dict[str, Any], idx: int) -> str:
    """Extracts a best-effort claim ID from standard JSON or X12 loop_2300 payloads."""
    top_level = item.get("claim_id")
    if top_level:
        return str(top_level)
    l2300 = item.get("loop_2300")
    if isinstance(l2300, dict):
        loop_id = l2300.get("claim_id") or l2300.get("clm_01")
        if loop_id:
            return str(loop_id)
    return f"INDEX-{idx}"


@dataclass(slots=True)
class _X12EnvelopeState:
    claim_type: ClaimType = ClaimType.PROFESSIONAL
    payer_lob: LineOfBusiness = LineOfBusiness.COMMERCIAL
    lob: LineOfBusiness = LineOfBusiness.COMMERCIAL
    member_id: str = "MEM-UNKNOWN"
    billing_npi: str = "0000000000"
    rendering_npi: str = "0000000000"
    filing_date: str = "2026-02-01"

    def apply_st(self, parts: List[str]) -> None:
        if (inferred_type := _claim_type_from_version(_part(parts, 3))) is not None:
            self.claim_type = inferred_type

    def apply_bht(self, parts: List[str]) -> None:
        if (parsed_filing := _format_x12_date(_part(parts, 4))):
            self.filing_date = parsed_filing

    def apply_nm1(self, role: str, parts: List[str]) -> None:
        if role == _NM1_BILLING_PROVIDER:
            npi = _part(parts, 9) or "0000000000"
            self.billing_npi = npi
            self.rendering_npi = npi
        elif role == _NM1_RECEIVER_PAYER:
            inferred = _infer_lob_from_text(_part(parts, 3))
            self.payer_lob = inferred if inferred is not None else LineOfBusiness.COMMERCIAL
            self.lob = self.payer_lob
        elif role == _NM1_SUBSCRIBER:
            sub_id = _part(parts, 9)
            self.member_id = sub_id or "MEM-UNKNOWN"
            inferred = _infer_lob_from_text(sub_id) if sub_id else None
            self.lob = inferred if inferred is not None else self.payer_lob


class _InvalidClaimsContainerError(ValueError):
    """Raised when a claims JSON root value is neither an object nor an array."""


@dataclass(frozen=True, slots=True)
class LoadedClaimRecord:
    """Single streamed record from a raw X12 or JSON claims file."""
    claim: Optional[Claim] = None
    raw_dict: Optional[Dict[str, Any]] = None
    rejection_reason: Optional[str] = None
    parse_error: Optional[str] = None
    claim_id: str = "UNKNOWN"


@dataclass(slots=True)
class _RawClaimState:
    in_claim: bool = False
    claim_id: str = "CLM-X12-RAW"
    claim_type_override: Optional[ClaimType] = None
    principal_diag: str = "R05.9"
    secondary_diags: List[str] = field(default_factory=list)
    drg_code: Optional[str] = None
    total_billed: float = 0.0
    admission_date: Optional[str] = None
    discharge_date: Optional[str] = None
    claim_service_date: str = "2026-01-15"
    lines: List[ClaimLine] = field(default_factory=list)

    def to_claim(self, envelope: _X12EnvelopeState) -> Claim:
        return Claim(
            claim_id=self.claim_id,
            claim_type=self.claim_type_override or envelope.claim_type,
            line_of_business=envelope.lob,
            member_id=envelope.member_id,
            billing_provider_npi=envelope.billing_npi,
            rendering_provider_npi=envelope.rendering_npi,
            principal_diagnosis=self.principal_diag,
            secondary_diagnoses=self.secondary_diags,
            lines=self.lines,
            total_billed_amount=self.total_billed,
            admission_date=self.admission_date,
            discharge_date=self.discharge_date,
            filing_date=envelope.filing_date,
            metadata={"drg_code": self.drg_code} if self.drg_code else {},
        )

    def apply_hi(self, elements: List[str]) -> None:
        for diag_elem in elements:
            if ":" not in diag_elem:
                continue
            qual, code = diag_elem.split(":", 1)
            qual = qual.upper()
            if qual in _HI_PRINCIPAL_QUALS:
                self.principal_diag = code
            elif qual in _HI_SECONDARY_QUALS:
                self.secondary_diags.append(code)
            elif qual == _HI_DRG_QUAL:
                self.drg_code = code

    def apply_dtp(self, parts: List[str]) -> None:
        if len(parts) <= 3 or not parts[3]:
            return
        parsed_dt = _format_x12_date(parts[3])
        if not parsed_dt:
            return
        qual = parts[1]
        if qual == _DTP_SERVICE_DATE:
            if self.lines:
                self.lines[-1].service_date = parsed_dt
            else:
                self.claim_service_date = parsed_dt
        elif qual == _DTP_ADMISSION_DATE:
            self.admission_date = parsed_dt
            self.claim_service_date = parsed_dt
        elif qual == _DTP_DISCHARGE_DATE:
            self.discharge_date = parsed_dt

    def append_service_line(self, tag: str, parts: List[str]) -> None:
        self.in_claim = True
        line_num = len(self.lines) + 1
        if tag == "SV1":
            comp = _part(parts, 1).split(":")
            self.lines.append(ClaimLine(
                line_number=line_num,
                procedure_code=_part(comp, 1, "99214"),
                billed_amount=_float_part(parts, 2),
                units=_float_part(parts, 4, 1.0),
                modifiers=[m for m in comp[2:] if m],
                service_date=self.claim_service_date,
            ))
        elif tag == "SV2":
            comp = _part(parts, 2).split(":")
            self.lines.append(ClaimLine(
                line_number=line_num,
                procedure_code=_part(comp, 1, "0001"),
                billed_amount=_float_part(parts, 3),
                units=_float_part(parts, 5, 1.0),
                revenue_code=_part(parts, 1, "0110"),
                drg_code=self.drg_code,
                service_date=self.claim_service_date,
            ))
        elif tag == "SV3":
            self.claim_type_override = ClaimType.DENTAL
            comp = _part(parts, 1).split(":")
            self.lines.append(ClaimLine(
                line_number=line_num,
                procedure_code=_part(comp, 1, "D0120"),
                billed_amount=_float_part(parts, 2),
                units=1.0,
                service_date=self.claim_service_date,
            ))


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

    def _validate_and_track_scope(self, claim: Claim) -> Tuple[Optional[Claim], Optional[str]]:
        is_valid, reason = validate_claim_scope(claim)
        if not is_valid:
            self._record_scope_rejection(claim, reason)
            return None, reason
        return claim, None

    def _parse_claim_dict(self, data: Dict[str, Any]) -> Claim:
        if not isinstance(data, dict):
            raise ValueError(f"Claim payload must be a JSON object, got {type(data).__name__}")
        if "interchange" in data or "functional_groups" in data or "loop_2300" in data:
            return self._parse_x12_json_loops(data)
        return Claim.from_dict(data)

    def load_claim_from_dict(self, data: Dict[str, Any]) -> Tuple[Optional[Claim], Optional[str]]:
        """Parses a dictionary into a Claim object and runs scope validation."""
        claim = self._parse_claim_dict(data)
        return self._validate_and_track_scope(claim)

    def iter_raw_x12_claims(self, file_path: str) -> Iterator[Tuple[Claim, Optional[str]]]:
        """Streams (claim, rejection_reason) directly from a raw .x12/.edi file without buffering all claims."""
        for claim in self._parse_x12_segments(_iter_x12_file_segments(file_path)):
            accepted, reason = self._validate_and_track_scope(claim)
            yield (accepted if accepted is not None else claim), reason

    def iter_claims_file(self, file_path: str) -> Iterator[LoadedClaimRecord]:
        """Streams LoadedClaimRecord entries from a raw X12 or JSON file; file-level I/O and JSON errors propagate."""
        if Path(file_path).suffix.lower() in X12_EXTENSIONS:
            for claim, reason in self.iter_raw_x12_claims(file_path):
                yield LoadedClaimRecord(
                    claim=claim if reason is None else None,
                    rejection_reason=reason,
                    claim_id=claim.claim_id,
                )
            return

        with open(file_path, "r", encoding="utf-8-sig") as f:
            content = json.load(f)
        if isinstance(content, dict):
            content = [content]
        elif not isinstance(content, list):
            raise _InvalidClaimsContainerError(
                f"Claims JSON must be an object or array, got {type(content).__name__}"
            )

        for idx, item in enumerate(content):
            if not isinstance(item, dict):
                yield LoadedClaimRecord(
                    claim_id=f"INDEX-{idx}",
                    parse_error=f"Item {idx} must be a JSON object, got {type(item).__name__}",
                )
                continue
            try:
                parsed_claim = self._parse_claim_dict(item)
            except (KeyError, TypeError, ValueError) as exc:
                claim_id = _extract_raw_claim_id(item, idx)
                yield LoadedClaimRecord(
                    raw_dict=item,
                    claim_id=claim_id,
                    parse_error=f"Failed to parse claim {claim_id}: {exc}",
                )
                continue
            claim, reason = self._validate_and_track_scope(parsed_claim)
            yield LoadedClaimRecord(
                claim=claim,
                raw_dict=item,
                rejection_reason=reason,
                claim_id=parsed_claim.claim_id,
            )

    def load_claims_file(self, file_path: str) -> Tuple[List[Claim], List[Dict[str, Any]], List[str]]:
        """Loads a claims JSON or raw X12 file containing one or more claims.
        Returns: (valid_claims, rejected_claims, errors)
        """
        is_x12 = Path(file_path).suffix.lower() in X12_EXTENSIONS
        valid_claims: List[Claim] = []
        rejected: List[Dict[str, Any]] = []
        errors: List[str] = []
        try:
            for rec in self.iter_claims_file(file_path):
                if rec.parse_error is not None:
                    errors.append(rec.parse_error)
                elif rec.rejection_reason is not None:
                    rejected.append({"claim_id": rec.claim_id, "reason": rec.rejection_reason})
                elif rec.claim is not None:
                    valid_claims.append(rec.claim)
        except FileNotFoundError:
            return [], [], [f"Claim file not found: {file_path}"]
        except _InvalidClaimsContainerError as exc:
            return [], [], [str(exc)]
        except Exception as exc:
            prefix = "Failed to parse raw X12 file" if is_x12 else "Failed to read claim JSON"
            return [], [], [f"{prefix}: {exc}"]
        return valid_claims, rejected, errors

    def _parse_x12_json_loops(self, x12_data: Dict[str, Any]) -> Claim:
        """Transforms x12-to-json-parser hierarchical loop segments into normalized Claim."""
        l2300 = x12_data.get("loop_2300", {})
        if not isinstance(l2300, dict):
            raise ValueError("loop_2300 must be a JSON object")

        claim_id = l2300.get("claim_id") or l2300.get("clm_01", "CLM-X12-001")
        total_billed = _first_not_none(l2300.get("total_charge_amount"), l2300.get("clm_02"), default=0.0)
        claim_type = _resolve_x12_json_claim_type(x12_data)

        if "line_of_business" not in x12_data or not x12_data["line_of_business"]:
            raise ValueError("Missing mandatory 'line_of_business' field in X12 loop payload.")
        lob_raw = str(x12_data["line_of_business"]).strip().upper()
        try:
            lob = LineOfBusiness(lob_raw)
        except ValueError as exc:
            raise ValueError(f"Unsupported line_of_business: '{lob_raw}'") from exc

        l2010ba = x12_data.get("loop_2010ba")
        l2010aa = x12_data.get("loop_2010aa")
        member_id = x12_data.get("member_id") or (
            l2010ba.get("subscriber_id", "MEM-000") if isinstance(l2010ba, dict) else "MEM-000"
        )
        billing_npi = x12_data.get("billing_provider_npi") or (
            l2010aa.get("npi", "0000000000") if isinstance(l2010aa, dict) else "0000000000"
        )
        rendering_npi = x12_data.get("rendering_provider_npi") or billing_npi
        principal_diag = l2300.get("principal_diagnosis", "R05.9")

        raw_l2400 = x12_data.get("loop_2400")
        if raw_l2400 is None:
            raw_l2400 = []
        elif not isinstance(raw_l2400, list):
            raise ValueError("loop_2400 must be a JSON array")

        lines: List[ClaimLine] = []
        for idx, l2400 in enumerate(raw_l2400, start=1):
            if not isinstance(l2400, dict):
                raise ValueError(f"loop_2400[{idx - 1}] must be a JSON object")
            sv1 = l2400.get("sv1") if isinstance(l2400.get("sv1"), dict) else {}
            sv2 = l2400.get("sv2") if isinstance(l2400.get("sv2"), dict) else {}
            lines.append(ClaimLine(
                line_number=idx,
                procedure_code=sv1.get("procedure_code") or sv2.get("procedure_code") or "99214",
                billed_amount=_first_not_none(sv1.get("charge_amount"), sv2.get("charge_amount"), default=0.0),
                units=_first_not_none(sv1.get("units"), sv2.get("units"), default=1.0),
                revenue_code=sv2.get("revenue_code"),
                modifiers=sv1.get("modifiers") or [],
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

    def _parse_x12_segments(self, segments: Iterable[str]) -> Iterator[Claim]:
        envelope = _X12EnvelopeState()
        state = _RawClaimState()

        for seg in segments:
            parts = seg.split("*")
            tag = parts[0].upper()
            role = _part(parts, 1) if tag == "NM1" else ""

            if (tag in _FLUSH_TAGS or (tag == "NM1" and role in _NM1_FLUSH_ROLES)) and state.in_claim:
                yield state.to_claim(envelope)
                state = _RawClaimState()

            if tag == "ST":
                envelope = _X12EnvelopeState()
                envelope.apply_st(parts)
            elif tag == "SE":
                envelope = _X12EnvelopeState()
            elif tag == "BHT":
                envelope.apply_bht(parts)
            elif tag == "NM1":
                envelope.apply_nm1(role, parts)
            elif tag == "CLM":
                state.in_claim = True
                if (cid := _part(parts, 1)):
                    state.claim_id = cid
                state.total_billed = _float_part(parts, 2)
            elif tag == "HI":
                state.apply_hi(parts[1:])
            elif tag == "DTP":
                state.apply_dtp(parts)
            elif tag in ("SV1", "SV2", "SV3"):
                state.append_service_line(tag, parts)

        if state.in_claim:
            yield state.to_claim(envelope)

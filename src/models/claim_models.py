"""Domain models for Claims (837P Professional & 837I Facility) and Scope Enforcement."""

from dataclasses import dataclass, field
from enum import Enum
import math
from typing import List, Optional, Dict, Any, Tuple
from src.models._serialization import dataclass_to_dict


def _coerce_finite_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Field '{field_name}' must be a finite number, got bool {value!r}.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{field_name}' must be a finite number, got {value!r}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"Field '{field_name}' must be finite, got {value!r}.")
    return num


class LineOfBusiness(str, Enum):
    COMMERCIAL = "COMMERCIAL"
    MEDICARE = "MEDICARE"
    MEDICAID = "MEDICAID"


class ClaimType(str, Enum):
    PROFESSIONAL = "PROFESSIONAL"  # 837P / CMS-1500
    FACILITY = "FACILITY"          # 837I / UB-04
    DENTAL = "DENTAL"              # 837D / Excluded
    VISION = "VISION"              # Standalone retail/optometric / Excluded
    PHARMACY = "PHARMACY"          # NCPDP / NDC outpatient scripts / Excluded


class ClaimScopeStatus(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


@dataclass(slots=True)
class ClaimLine:
    line_number: int
    procedure_code: str  # CPT / HCPCS / CDT
    billed_amount: float
    units: float = 1.0
    revenue_code: Optional[str] = None  # Mandatory for Facility 837I
    modifiers: List[str] = field(default_factory=list)  # e.g., ["25"], ["26"], ["TC"], ["59"]
    service_date: str = "2026-01-15"
    place_of_service: Optional[str] = "11"  # Office, Hospital, etc.
    rendering_npi: Optional[str] = None
    drg_code: Optional[str] = None          # For Inpatient Facility
    is_carve_out: bool = False

    def __post_init__(self) -> None:
        if self.modifiers is None:
            self.modifiers = []
        elif not isinstance(self.modifiers, list):
            raise ValueError(f"Field 'modifiers' must be a list, got {type(self.modifiers).__name__}.")
        self.billed_amount = _coerce_finite_float(self.billed_amount, "billed_amount")
        self.units = _coerce_finite_float(self.units, "units")

    def to_dict(self) -> Dict[str, Any]:
        return dataclass_to_dict(self)


@dataclass(slots=True)
class Claim:
    claim_id: str
    claim_type: ClaimType
    line_of_business: LineOfBusiness
    member_id: str
    billing_provider_npi: str
    rendering_provider_npi: str
    principal_diagnosis: str
    lines: List[ClaimLine]
    total_billed_amount: float
    facility_type_code: Optional[str] = None  # e.g., "111" (Inpatient), "131" (Outpatient)
    admission_date: Optional[str] = None
    discharge_date: Optional[str] = None
    secondary_diagnoses: List[str] = field(default_factory=list)
    filing_date: str = "2026-02-01"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.secondary_diagnoses is None:
            self.secondary_diagnoses = []
        elif not isinstance(self.secondary_diagnoses, list):
            raise ValueError(f"Field 'secondary_diagnoses' must be a list, got {type(self.secondary_diagnoses).__name__}.")
        if self.metadata is None:
            self.metadata = {}
        elif not isinstance(self.metadata, dict):
            raise ValueError(f"Field 'metadata' must be a mapping, got {type(self.metadata).__name__}.")
        self.total_billed_amount = _coerce_finite_float(self.total_billed_amount, "total_billed_amount")

    def to_dict(self) -> Dict[str, Any]:
        return dataclass_to_dict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Claim":
        raw_lines = data.get("lines", [])
        if raw_lines is None:
            raw_lines = []
        if not isinstance(raw_lines, list):
            raise ValueError(f"Field 'lines' must be a list, got {type(raw_lines).__name__}.")
        lines = []
        for idx, line in enumerate(raw_lines):
            if not isinstance(line, dict):
                raise ValueError(f"Claim line at index {idx} must be an object, got {type(line).__name__}.")
            lines.append(ClaimLine(**line))
        claim_type = ClaimType(data.get("claim_type", "PROFESSIONAL"))
        lob = LineOfBusiness(data.get("line_of_business", "COMMERCIAL"))
        return cls(
            claim_id=data["claim_id"],
            claim_type=claim_type,
            line_of_business=lob,
            member_id=data["member_id"],
            billing_provider_npi=data["billing_provider_npi"],
            rendering_provider_npi=data["rendering_provider_npi"],
            principal_diagnosis=data["principal_diagnosis"],
            secondary_diagnoses=data.get("secondary_diagnoses", []),
            lines=lines,
            total_billed_amount=_coerce_finite_float(data["total_billed_amount"], "total_billed_amount"),
            facility_type_code=data.get("facility_type_code"),
            admission_date=data.get("admission_date"),
            discharge_date=data.get("discharge_date"),
            filing_date=data.get("filing_date", "2026-02-01"),
            metadata=data.get("metadata", {}),
        )


_EXCLUDED_CLAIM_TYPES = frozenset({ClaimType.DENTAL, ClaimType.VISION, ClaimType.PHARMACY})
_VALID_LOBS = frozenset(LineOfBusiness)


def validate_claim_scope(claim: Claim) -> Tuple[bool, Optional[str]]:
    """Enforces scope boundaries:
    - Supported LOBs: Commercial, Medicare, Medicaid
    - Supported Claim Types: Professional, Facility
    - Excluded: Dental, Vision, Pharmacy
    """
    if claim.claim_type in _EXCLUDED_CLAIM_TYPES:
        return False, f"REJECT_UNSUPPORTED_LOB_EXCLUSION: Claim type '{claim.claim_type.value}' is excluded from Pricing Hub processing."

    if claim.line_of_business not in _VALID_LOBS:
        lob_label = getattr(claim.line_of_business, "value", claim.line_of_business)
        return False, f"REJECT_UNSUPPORTED_LOB: Line of business '{lob_label}' is unsupported."

    return True, None

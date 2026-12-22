"""Domain models for Real-Time Pricing Load Monitoring, Stalled Bottleneck Tracking, and SLAs."""

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Dict, Any
from src.models._serialization import dataclass_to_dict


class LoadStatus(str, Enum):
    OUTSTANDING = "OUTSTANDING"  # Queued / In-flight
    LOADED = "LOADED"            # Successfully validated & ready for claim adjudication
    STALLED = "STALLED"          # Blocked by missing dependency, date overlap, or schema issue


class BottleneckReason(str, Enum):
    NONE = "NONE"
    MISSING_FEE_SCHEDULE = "MISSING_FEE_SCHEDULE"
    PROVIDER_NPI_UNMAPPED = "PROVIDER_NPI_UNMAPPED"
    RATE_CARD_DATE_OVERLAP = "RATE_CARD_DATE_OVERLAP"
    VALIDATION_VARIANCE_BREACH = "VALIDATION_VARIANCE_BREACH"
    SCHEMA_CORRUPTION = "SCHEMA_CORRUPTION"
    DEPENDENCY_TIMEOUT = "DEPENDENCY_TIMEOUT"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AlertType(str, Enum):
    STALLED_LOAD_DETECTED = "STALLED_LOAD_DETECTED"
    SLA_BREACH_WARNING = "SLA_BREACH_WARNING"
    BATCH_VALIDATION_FAILURE = "BATCH_VALIDATION_FAILURE"

    def __str__(self) -> str:
        return self.value


@dataclass(slots=True)
class PricingLoadRecord:
    load_id: str
    contract_id: str
    line_of_business: str
    total_claims: int
    loaded_claims: int = 0
    failed_claims: int = 0
    status: LoadStatus = LoadStatus.OUTSTANDING
    bottleneck_reason: BottleneckReason = BottleneckReason.NONE
    bottleneck_details: Optional[str] = None
    created_at: str = "2026-09-02T10:00:00Z"
    updated_at: str = "2026-09-02T10:00:00Z"
    target_sla_seconds: int = 14400  # 4 hours
    elapsed_seconds: int = 0
    estimated_completion_time: Optional[str] = None
    is_sla_breached: bool = False

    @property
    def completion_percentage(self) -> float:
        if self.total_claims <= 0:
            return 100.0 if self.status == LoadStatus.LOADED else 0.0
        pct = round(((self.loaded_claims + self.failed_claims) / self.total_claims) * 100.0, 1)
        return min(100.0, max(0.0, pct))

    def to_dict(self) -> Dict[str, Any]:
        payload = dataclass_to_dict(self)
        payload["completion_percentage"] = self.completion_percentage
        return payload


@dataclass(slots=True)
class PricingHubAlert:
    alert_id: str
    timestamp: str
    severity: AlertSeverity
    alert_type: AlertType | str
    message: str
    load_id: Optional[str] = None
    claim_id: Optional[str] = None
    action_required: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return dataclass_to_dict(self)

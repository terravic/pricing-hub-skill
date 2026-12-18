"""Bottleneck Identification & Root-Cause Diagnostic Analyzer."""

from datetime import datetime, timedelta, timezone
import math
from typing import Optional, Tuple
from src.config import get_sla_threshold
from src.models.monitoring_models import (
    BottleneckReason,
    PricingLoadRecord,
    LoadStatus,
)
from src.models.contract_models import ContractRateCard
from src.monitoring.alert_dispatcher import _format_duration


class BottleneckAnalyzer:
    """Pinpoints bottlenecks in pricing loads and forecasts completion times."""

    def __init__(
        self,
        batch_failure_alert_rate: Optional[float] = None,
        outstanding_warning_seconds: Optional[int] = None,
    ):
        self.batch_failure_alert_rate = get_sla_threshold(
            "batch_failure_alert_rate", 0.02, batch_failure_alert_rate
        )
        self.outstanding_warning_seconds = get_sla_threshold(
            "outstanding_warning_seconds", 7200, outstanding_warning_seconds
        )

    def diagnose_load(
        self,
        record: PricingLoadRecord,
        contract: Optional[ContractRateCard] = None,
        provider_registered: bool = True,
        has_date_conflict: bool = False,
    ) -> Tuple[BottleneckReason, Optional[str], Optional[str]]:
        """Diagnoses why a load is STALLED or at risk of SLA breach.
        Returns (BottleneckReason, details, remediation_action).
        """
        if has_date_conflict:
            date_window = f"[{contract.effective_start} - {contract.effective_end}] " if contract else ""
            return (
                BottleneckReason.RATE_CARD_DATE_OVERLAP,
                f"Rate card effective dates {date_window}overlap with an existing active schedule for contract {record.contract_id}.",
                "Resolve date window boundaries in contract metadata before re-ingesting.",
            )

        if not provider_registered:
            return (
                BottleneckReason.PROVIDER_NPI_UNMAPPED,
                f"Provider NPIs associated with contract '{record.contract_id}' are not mapped in provider credentialing registry.",
                "Map provider NPIs to active billing entity in Provider Master Index.",
            )

        if contract and not contract.has_pricing_rules:
            return (
                BottleneckReason.MISSING_FEE_SCHEDULE,
                f"Contract '{record.contract_id}' contains zero valid fee schedule entries, DRG rates, percent of charge rules, or per diem rates.",
                "Upload completed Exhibit A fee schedule file or DRG base rate schedule.",
            )

        if record.total_claims > 0 and (record.failed_claims / record.total_claims) > self.batch_failure_alert_rate:
            fail_pct = round((record.failed_claims / record.total_claims) * 100.0, 2)
            threshold_pct = round(self.batch_failure_alert_rate * 100.0, 2)
            return (
                BottleneckReason.VALIDATION_VARIANCE_BREACH,
                f"Batch validation failure rate of {fail_pct}% exceeds the {threshold_pct}% quality gate threshold.",
                "Review discrepancy report, verify modifier rules (-25, -51), and update rate card parameters.",
            )

        is_incomplete = (
            record.total_claims <= 0
            or (record.loaded_claims + record.failed_claims) < record.total_claims
        )
        if (
            record.status != LoadStatus.LOADED
            and is_incomplete
            and record.elapsed_seconds > self.outstanding_warning_seconds
        ):
            elapsed_label = _format_duration(record.elapsed_seconds)
            limit_label = _format_duration(self.outstanding_warning_seconds)
            return (
                BottleneckReason.DEPENDENCY_TIMEOUT,
                f"Load processing time ({elapsed_label}) exceeded outstanding threshold ({limit_label}).",
                "Restart pricing ingestion worker or inspect queue deadlocks.",
            )

        return BottleneckReason.NONE, None, None

    def calculate_eta(
        self,
        record: PricingLoadRecord,
        throughput_claims_per_sec: float = 250.0,
    ) -> str:
        """Calculates Estimated Completion Time (ETA) for a load."""
        if record.status == LoadStatus.LOADED:
            return "COMPLETED"
        if record.status == LoadStatus.STALLED:
            return "STALLED - ETA PAUSED"

        remaining = max(0, record.total_claims - (record.loaded_claims + record.failed_claims))
        if (
            isinstance(throughput_claims_per_sec, bool)
            or not isinstance(throughput_claims_per_sec, (int, float))
            or not math.isfinite(throughput_claims_per_sec)
            or throughput_claims_per_sec <= 0
        ):
            return "UNKNOWN"

        secs_needed = remaining / throughput_claims_per_sec
        try:
            eta_dt = datetime.now(timezone.utc) + timedelta(seconds=secs_needed)
        except OverflowError:
            return "UNKNOWN"
        return eta_dt.strftime("%Y-%m-%d %H:%M:%S UTC")

"""Real-Time Pricing Load Tracker & Bottleneck Monitoring System."""

import uuid
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from src.config import get_sla_threshold
from src.models.monitoring_models import (
    PricingLoadRecord,
    LoadStatus,
    BottleneckReason,
)
from src.monitoring.bottleneck_analyzer import BottleneckAnalyzer
from src.monitoring.alert_dispatcher import AlertDispatcher
from src.models.contract_models import ContractRateCard


class PricingLoadTracker:
    """Monitors all pricing loads in real time, categorizes statuses, and pinpoints bottlenecks."""

    def __init__(self, target_sla_seconds: Optional[int] = None):
        self.target_sla_seconds = get_sla_threshold(
            "stalled_sla_limit_seconds", 14400, target_sla_seconds
        )
        self.loads: Dict[str, PricingLoadRecord] = {}
        self.analyzer = BottleneckAnalyzer()
        self.dispatcher = AlertDispatcher()

    def _require_load(self, load_id: str) -> PricingLoadRecord:
        record = self.loads.get(load_id)
        if not record:
            raise ValueError(f"Pricing load '{load_id}' not found.")
        return record

    def _transition_to_stalled(
        self,
        record: PricingLoadRecord,
        reason: BottleneckReason,
        details: Optional[str],
        action_required: str,
    ) -> None:
        was_same_stall = record.status == LoadStatus.STALLED and record.bottleneck_reason == reason
        record.status = LoadStatus.STALLED
        record.bottleneck_reason = reason
        record.bottleneck_details = details
        if not was_same_stall:
            self.dispatcher.dispatch_stalled_load_alert(record, details or "", action_required)

    @staticmethod
    def _clear_bottleneck(record: PricingLoadRecord, status: LoadStatus) -> None:
        record.status = status
        record.bottleneck_reason = BottleneckReason.NONE
        record.bottleneck_details = None

    def register_load(
        self,
        contract_id: str,
        line_of_business: str,
        total_claims: int,
        load_id: Optional[str] = None,
    ) -> PricingLoadRecord:
        """Registers a new pricing load in the pipeline with OUTSTANDING status."""
        if isinstance(total_claims, bool) or not isinstance(total_claims, int) or total_claims < 0:
            raise ValueError(f"total_claims must be a non-negative integer, got {total_claims!r}.")
        lid = load_id or f"LOAD-{line_of_business[:4]}-{uuid.uuid4().hex[:6].upper()}"
        now_str = datetime.now(timezone.utc).isoformat()

        record = PricingLoadRecord(
            load_id=lid,
            contract_id=contract_id,
            line_of_business=line_of_business,
            total_claims=total_claims,
            created_at=now_str,
            updated_at=now_str,
            target_sla_seconds=self.target_sla_seconds,
        )
        record.estimated_completion_time = self.analyzer.calculate_eta(record)
        self.loads[lid] = record
        return record

    def update_progress(
        self,
        load_id: str,
        loaded_increment: int = 0,
        failed_increment: int = 0,
        elapsed_seconds: Optional[int] = None,
        contract: Optional[ContractRateCard] = None,
        provider_registered: bool = True,
        has_date_conflict: bool = False,
    ) -> PricingLoadRecord:
        """Updates claim processing counts and checks for bottlenecks/SLAs."""
        if isinstance(loaded_increment, bool) or loaded_increment < 0:
            raise ValueError(f"loaded_increment must be non-negative, got {loaded_increment!r}.")
        if isinstance(failed_increment, bool) or failed_increment < 0:
            raise ValueError(f"failed_increment must be non-negative, got {failed_increment!r}.")
        if elapsed_seconds is not None and (isinstance(elapsed_seconds, bool) or elapsed_seconds < 0):
            raise ValueError(f"elapsed_seconds must be non-negative, got {elapsed_seconds!r}.")

        record = self._require_load(load_id)

        record.loaded_claims += loaded_increment
        record.failed_claims += failed_increment
        if elapsed_seconds is not None:
            record.elapsed_seconds = elapsed_seconds

        record.updated_at = datetime.now(timezone.utc).isoformat()

        # Run Bottleneck Diagnostic and update status BEFORE SLA alert dispatch so severity reflects STALLED state
        reason, details, action = self.analyzer.diagnose_load(
            record,
            contract=contract,
            provider_registered=provider_registered,
            has_date_conflict=has_date_conflict,
        )

        if reason != BottleneckReason.NONE:
            self._transition_to_stalled(record, reason, details, action or "")
        elif (record.loaded_claims + record.failed_claims) >= record.total_claims and record.total_claims > 0:
            self._clear_bottleneck(record, LoadStatus.LOADED)
        elif record.status == LoadStatus.STALLED:
            # Recover to OUTSTANDING once bottleneck clears prior to 100% completion
            self._clear_bottleneck(record, LoadStatus.OUTSTANDING)

        if record.elapsed_seconds > record.target_sla_seconds and not record.is_sla_breached:
            record.is_sla_breached = True
            self.dispatcher.dispatch_sla_breach_alert(record)

        record.estimated_completion_time = self.analyzer.calculate_eta(record)
        return record

    def mark_stalled(
        self,
        load_id: str,
        reason: BottleneckReason,
        details: str,
        action_required: str,
    ) -> PricingLoadRecord:
        """Manually forces a load to STALLED status with root cause."""
        record = self._require_load(load_id)

        record.updated_at = datetime.now(timezone.utc).isoformat()
        self._transition_to_stalled(record, reason, details, action_required)
        record.estimated_completion_time = self.analyzer.calculate_eta(record)
        return record

    def mark_completed(self, load_id: str) -> PricingLoadRecord:
        """Marks a load as LOADED (ready for claim execution)."""
        record = self._require_load(load_id)

        self._clear_bottleneck(record, LoadStatus.LOADED)
        record.loaded_claims = max(0, record.total_claims - record.failed_claims)
        record.updated_at = datetime.now(timezone.utc).isoformat()
        record.estimated_completion_time = self.analyzer.calculate_eta(record)
        return record

    def get_pipeline_summary(self) -> Dict[str, Any]:
        """Returns real-time pipeline status breakdown and bottleneck overview."""
        counts = {status.value: 0 for status in LoadStatus}
        sla_breached = 0
        stalled_details = []

        for record in self.loads.values():
            counts[record.status.value] += 1
            if record.is_sla_breached:
                sla_breached += 1
            if record.status == LoadStatus.STALLED:
                stalled_details.append({
                    "load_id": record.load_id,
                    "contract_id": record.contract_id,
                    "reason": record.bottleneck_reason.value,
                    "details": record.bottleneck_details,
                    "elapsed_hours": round(record.elapsed_seconds / 3600, 1),
                })

        return {
            "total_loads": len(self.loads),
            "status_counts": counts,
            "sla_breaches": sla_breached,
            "stalled_bottlenecks": stalled_details,
            "active_alerts_count": len(self.dispatcher.alerts),
        }

"""Real-Time Alert Dispatcher for Pricing Loads and SLA Breaches."""

import uuid
from datetime import datetime, timezone
from typing import List, Optional
from src.models.monitoring_models import (
    PricingHubAlert,
    AlertSeverity,
    AlertType,
    PricingLoadRecord,
    LoadStatus,
)


def format_duration(seconds: int) -> str:
    """Formats a duration in seconds without truncating sub-hour intervals to '0 hours'."""
    if seconds >= 3600:
        hours = seconds / 3600
        return f"{int(hours)} hours" if seconds % 3600 == 0 else f"{hours:.1f} hours"
    if seconds >= 60:
        mins = seconds / 60
        return f"{int(mins)} minutes" if seconds % 60 == 0 else f"{mins:.1f} minutes"
    return f"{seconds} seconds"


class AlertDispatcher:
    """Dispatches and maintains real-time alerts for stalled loads, SLA risks, and validation failures."""

    def __init__(self):
        self.alerts: List[PricingHubAlert] = []

    def _emit(
        self,
        prefix: str,
        severity: AlertSeverity,
        alert_type: AlertType | str,
        message: str,
        load_id: str,
        action_required: str,
    ) -> PricingHubAlert:
        alert = PricingHubAlert(
            alert_id=f"ALT-{prefix}-{uuid.uuid4().hex[:8].upper()}",
            timestamp=datetime.now(timezone.utc).isoformat(),
            severity=severity,
            alert_type=alert_type,
            message=message,
            load_id=load_id,
            action_required=action_required,
        )
        self.alerts.append(alert)
        return alert

    def dispatch_stalled_load_alert(
        self,
        record: PricingLoadRecord,
        root_cause: str,
        action_required: str,
    ) -> PricingHubAlert:
        """Dispatches a CRITICAL alert when a pricing load stalls."""
        return self._emit(
            prefix="STALL",
            severity=AlertSeverity.CRITICAL,
            alert_type=AlertType.STALLED_LOAD_DETECTED,
            message=f"Pricing Load '{record.load_id}' (Contract: {record.contract_id}) has STALLED. Reason: {root_cause}",
            load_id=record.load_id,
            action_required=action_required,
        )

    def dispatch_sla_breach_alert(
        self,
        record: PricingLoadRecord,
    ) -> PricingHubAlert:
        """Dispatches an alert when load duration exceeds its target SLA."""
        target_str = format_duration(record.target_sla_seconds)
        elapsed_str = format_duration(record.elapsed_seconds)
        severity = AlertSeverity.CRITICAL if record.status == LoadStatus.STALLED else AlertSeverity.WARNING
        return self._emit(
            prefix="SLA",
            severity=severity,
            alert_type=AlertType.SLA_BREACH_WARNING,
            message=f"Pricing Load '{record.load_id}' has breached target SLA of {target_str} (Elapsed: {elapsed_str}).",
            load_id=record.load_id,
            action_required="Escalate to Pricing Operations Lead; expedite bottleneck resolution.",
        )

    def dispatch_validation_failure_alert(
        self,
        load_id: str,
        failure_rate_pct: float,
        discrepancy_count: int,
    ) -> PricingHubAlert:
        """Dispatches an alert when batch allowable validation fails above tolerance."""
        return self._emit(
            prefix="VAL",
            severity=AlertSeverity.CRITICAL,
            alert_type=AlertType.BATCH_VALIDATION_FAILURE,
            message=f"Quality gate breach in Load '{load_id}': {failure_rate_pct}% failure rate ({discrepancy_count} discrepancies).",
            load_id=load_id,
            action_required="Halt production migration. Inspect rate card differences and rerun parity checks.",
        )

    def get_active_alerts(self, severity: Optional[AlertSeverity] = None) -> List[PricingHubAlert]:
        if severity:
            return [a for a in self.alerts if a.severity == severity]
        return list(self.alerts)

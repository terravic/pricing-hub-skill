"""Tests for Real-Time Pricing Load Monitoring, Stalled Bottleneck Tracking, and SLAs."""

import pytest
from src.monitoring.alert_dispatcher import AlertDispatcher
from src.monitoring.load_tracker import PricingLoadTracker
from src.monitoring.bottleneck_analyzer import BottleneckAnalyzer
from src.models.contract_models import ContractRateCard
from src.models.claim_models import LineOfBusiness
from src.models.monitoring_models import LoadStatus, BottleneckReason, AlertSeverity, AlertType, PricingLoadRecord


def test_load_lifecycle_outstanding_to_loaded():
    tracker = PricingLoadTracker(target_sla_seconds=7200)
    record = tracker.register_load("CTR-COMM-2026", "COMMERCIAL", 100, "LOAD-TEST-01")

    assert record.status == LoadStatus.OUTSTANDING
    assert record.completion_percentage == 0.0

    tracker.update_progress("LOAD-TEST-01", loaded_increment=50, elapsed_seconds=1200)
    rec = tracker.loads["LOAD-TEST-01"]
    assert rec.status == LoadStatus.OUTSTANDING
    assert rec.completion_percentage == 50.0

    tracker.update_progress("LOAD-TEST-01", loaded_increment=50, elapsed_seconds=2400)
    rec = tracker.loads["LOAD-TEST-01"]
    assert rec.status == LoadStatus.LOADED
    assert rec.completion_percentage == 100.0


def test_stalled_load_detection_recovery_and_dedup_alerting():
    tracker = PricingLoadTracker(target_sla_seconds=7200)
    tracker.register_load("CTR-MCD-MCO-2026", "MEDICAID", 200, "LOAD-TEST-STALL")

    tracker.update_progress("LOAD-TEST-STALL", loaded_increment=5, elapsed_seconds=1000, provider_registered=False)
    rec = tracker.loads["LOAD-TEST-STALL"]
    assert rec.status == LoadStatus.STALLED
    assert rec.bottleneck_reason == BottleneckReason.PROVIDER_NPI_UNMAPPED
    assert "not mapped" in rec.bottleneck_details

    # Repeated update under same stall reason does NOT emit duplicate stall alert
    tracker.update_progress("LOAD-TEST-STALL", loaded_increment=0, elapsed_seconds=1100, provider_registered=False)
    stall_alerts = [a for a in tracker.dispatcher.alerts if a.alert_type == "STALLED_LOAD_DETECTED"]
    assert len(stall_alerts) == 1
    assert stall_alerts[0].severity == AlertSeverity.CRITICAL

    # Once bottleneck resolves prior to 100%, load transitions back to OUTSTANDING
    tracker.update_progress("LOAD-TEST-STALL", loaded_increment=50, elapsed_seconds=1200, provider_registered=True)
    assert rec.status == LoadStatus.OUTSTANDING
    assert rec.bottleneck_reason == BottleneckReason.NONE
    assert rec.bottleneck_details is None


def test_sla_breach_detection_severity_and_subhour_formatting():
    # Default SLA wired from configs/pricing_hub_config.yaml (14400s)
    default_tracker = PricingLoadTracker()
    assert default_tracker.target_sla_seconds == 14400

    # Sub-hour SLA breach on a STALLED load must emit CRITICAL severity and non-zero duration text
    tracker = PricingLoadTracker(target_sla_seconds=1800)  # 30 minutes
    tracker.register_load("CTR-MED-ADV-2026", "MEDICARE", 500, "LOAD-TEST-SLA")
    tracker.update_progress("LOAD-TEST-SLA", loaded_increment=100, elapsed_seconds=2400, provider_registered=False)
    rec = tracker.loads["LOAD-TEST-SLA"]

    assert rec.is_sla_breached is True
    sla_alerts = [a for a in tracker.dispatcher.alerts if a.alert_type == "SLA_BREACH_WARNING"]
    assert len(sla_alerts) == 1
    assert sla_alerts[0].severity == AlertSeverity.CRITICAL
    assert "0 hours" not in sla_alerts[0].message
    assert "30 minutes" in sla_alerts[0].message


def test_completion_percentage_bounds_and_per_diem_contract_check():
    empty_rec = PricingLoadRecord("L0", "CTR", "COMMERCIAL", total_claims=0)
    assert empty_rec.completion_percentage == 0.0

    over_rec = PricingLoadRecord("L1", "CTR", "COMMERCIAL", total_claims=100, loaded_claims=140)
    assert over_rec.completion_percentage == 100.0

    per_diem_only = ContractRateCard(
        contract_id="CTR-PD",
        contract_name="Per Diem Only",
        line_of_business=LineOfBusiness.COMMERCIAL,
        provider_npi_list=["1111111111"],
        effective_start="2026-01-01",
        effective_end="2026-12-31",
        per_diem_rates={"0110": 1500.0},
    )
    reason, _, _ = BottleneckAnalyzer().diagnose_load(
        PricingLoadRecord("L2", "CTR-PD", "COMMERCIAL", total_claims=10),
        contract=per_diem_only,
    )
    assert reason == BottleneckReason.NONE


def test_dependency_timeout_no_oscillation_and_allows_completion():
    tracker = PricingLoadTracker(target_sla_seconds=14400)
    tracker.register_load("CTR-COMM-2026", "COMMERCIAL", 1000, "LOAD-TIMEOUT")

    # 1. Exceeding outstanding warning threshold transitions to STALLED once
    rec = tracker.update_progress("LOAD-TIMEOUT", loaded_increment=100, elapsed_seconds=7500)
    assert rec.status == LoadStatus.STALLED
    assert rec.bottleneck_reason == BottleneckReason.DEPENDENCY_TIMEOUT

    # 2. Subsequent heartbeats while still incomplete must stay STALLED without oscillating or spamming alerts
    for secs in (8000, 8500, 9000):
        rec = tracker.update_progress("LOAD-TIMEOUT", loaded_increment=0, elapsed_seconds=secs)
        assert rec.status == LoadStatus.STALLED
        assert rec.bottleneck_reason == BottleneckReason.DEPENDENCY_TIMEOUT
    stall_alerts = [a for a in tracker.dispatcher.alerts if a.alert_type == "STALLED_LOAD_DETECTED"]
    assert len(stall_alerts) == 1

    # 3. Completing all claims after >2h transitions cleanly to LOADED (not STALLED)
    rec = tracker.update_progress("LOAD-TIMEOUT", loaded_increment=900, elapsed_seconds=9500)
    assert rec.status == LoadStatus.LOADED
    assert rec.bottleneck_reason == BottleneckReason.NONE

    # 4. Single-step completion exceeding 2h also transitions directly to LOADED
    tracker.register_load("CTR-COMM-2026", "COMMERCIAL", 500, "LOAD-DONE-SLOW")
    rec_done = tracker.update_progress("LOAD-DONE-SLOW", loaded_increment=500, elapsed_seconds=8000)
    assert rec_done.status == LoadStatus.LOADED
    assert rec_done.bottleneck_reason == BottleneckReason.NONE


def test_monitoring_edge_cases_nan_eta_negative_inputs_and_formatting():
    analyzer = BottleneckAnalyzer(outstanding_warning_seconds=30)
    rec = PricingLoadRecord("L-EDGE", "CTR-1", "COMMERCIAL", total_claims=100, elapsed_seconds=45)

    # Non-finite, oversized-int, or extreme throughput does not crash calculate_eta
    assert analyzer.calculate_eta(rec, throughput_claims_per_sec=float("nan")) == "UNKNOWN"
    assert analyzer.calculate_eta(rec, throughput_claims_per_sec=float("inf")) == "UNKNOWN"
    assert analyzer.calculate_eta(rec, throughput_claims_per_sec=10**400) == "UNKNOWN"
    assert analyzer.calculate_eta(rec, throughput_claims_per_sec=1e-300) == "UNKNOWN"

    # Date conflict without contract avoids "[ - ]" placeholder; sub-minute timeout avoids "0 mins"
    _, date_details, _ = analyzer.diagnose_load(rec, contract=None, has_date_conflict=True)
    assert "[ - ]" not in date_details
    _, timeout_details, _ = analyzer.diagnose_load(rec)
    assert "45 seconds" in timeout_details and "30 seconds" in timeout_details

    # Negative inputs fail closed
    tracker = PricingLoadTracker()
    with pytest.raises(ValueError):
        tracker.register_load("CTR-1", "COMMERCIAL", -10)
    tracker.register_load("CTR-1", "COMMERCIAL", 100, "L-NEG")
    with pytest.raises(ValueError):
        tracker.update_progress("L-NEG", loaded_increment=-1)
    with pytest.raises(ValueError):
        tracker.update_progress("L-NEG", elapsed_seconds=-5)


def test_alert_type_enum_formatting_serialization_and_validation_alert():
    dispatcher = AlertDispatcher()
    rec = PricingLoadRecord("L-ENUM", "CTR-1", "COMMERCIAL", total_claims=100, elapsed_seconds=15000)

    stall_alert = dispatcher.dispatch_stalled_load_alert(rec, "Root cause", "Action")
    sla_alert = dispatcher.dispatch_sla_breach_alert(rec)
    val_alert = dispatcher.dispatch_validation_failure_alert("L-ENUM", 4.5, 9)

    expected = [
        (stall_alert, AlertType.STALLED_LOAD_DETECTED, "STALLED_LOAD_DETECTED"),
        (sla_alert, AlertType.SLA_BREACH_WARNING, "SLA_BREACH_WARNING"),
        (val_alert, AlertType.BATCH_VALIDATION_FAILURE, "BATCH_VALIDATION_FAILURE"),
    ]
    for alert, expected_enum, expected_str in expected:
        assert isinstance(alert.alert_type, AlertType)
        assert alert.alert_type is expected_enum
        assert str(alert.alert_type) == expected_str
        assert f"{alert.alert_type}" == expected_str
        serialized = alert.to_dict()["alert_type"]
        assert type(serialized) is str
        assert serialized == expected_str

    assert val_alert.severity == AlertSeverity.CRITICAL
    assert "4.5%" in val_alert.message and "9 discrepancies" in val_alert.message

"""Tests for Automated Allowable Verification and Discrepancy Detection."""

import json
from pathlib import Path
import pytest
from src.verification.discrepancy_detector import DiscrepancyDetector
from src.verification.audit_log_generator import AuditLogGenerator
from src.verification.validation_runner import ValidationRunner
from src.models.pricing_models import (
    PricedClaim,
    PricedClaimLine,
    ClaimLineDisposition,
    PricingMethodology,
    DiscrepancyType,
)
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness


def test_discrepancy_detector_flags_allowable_mismatch():
    detector = DiscrepancyDetector(allowable_tolerance=0.01)

    priced = PricedClaim(
        claim_id="CLM-DISC-01",
        total_billed=250.0,
        total_allowable=165.00,
        overall_disposition=ClaimLineDisposition.PAID,
        contract_id="CTR-COMM-2026",
        lines=[
            PricedClaimLine(
                line_number=1,
                procedure_code="99214",
                billed_amount=250.0,
                allowable_amount=165.00,
                pricing_methodology=PricingMethodology.FEE_SCHEDULE,
                disposition=ClaimLineDisposition.PAID,
            )
        ],
    )

    ground_truth = {
        "claim_id": "CLM-DISC-01",
        "expected_total_allowable": 180.00,
        "expected_disposition": "PAID",
        "line_expectations": [
            {
                "line_number": 1,
                "expected_allowable": 180.00,
                "expected_disposition": "PAID",
            }
        ],
    }

    discrepancies = detector.compare_claim(priced, ground_truth)
    assert len(discrepancies) >= 1
    d = discrepancies[0]
    assert d.discrepancy_type == DiscrepancyType.ALLOWABLE_MISMATCH
    assert d.variance_amount == 15.00


def test_discrepancy_detector_flags_disposition_mismatch():
    detector = DiscrepancyDetector(allowable_tolerance=0.01)

    priced = PricedClaim(
        claim_id="CLM-DISC-02",
        total_billed=250.0,
        total_allowable=0.00,
        overall_disposition=ClaimLineDisposition.DENIED,
        contract_id="CTR-COMM-2026",
        lines=[
            PricedClaimLine(
                line_number=1,
                procedure_code="99214",
                billed_amount=250.0,
                allowable_amount=0.00,
                pricing_methodology=PricingMethodology.FEE_SCHEDULE,
                disposition=ClaimLineDisposition.DENIED,
            )
        ],
    )

    ground_truth = {
        "claim_id": "CLM-DISC-02",
        "expected_total_allowable": 165.00,
        "expected_disposition": "PAID",
        "line_expectations": [
            {
                "line_number": 1,
                "expected_allowable": 165.00,
                "expected_disposition": "PAID",
            }
        ],
    }

    discrepancies = detector.compare_claim(priced, ground_truth)
    disp_discs = [d for d in discrepancies if d.discrepancy_type == DiscrepancyType.DISPOSITION_MISMATCH]
    assert len(disp_discs) >= 1


def test_discrepancy_detector_respects_falsy_zero_allowable():
    detector = DiscrepancyDetector()
    assert detector.max_variance_tolerance == 0.0001  # Wired from configs/pricing_hub_config.yaml

    priced = PricedClaim(
        claim_id="CLM-ZERO-01",
        total_billed=250.0,
        total_allowable=0.00,
        overall_disposition=ClaimLineDisposition.DENIED,
        contract_id="CTR-COMM-2026",
        lines=[],
    )
    # Primary key is explicitly 0.0 while fallback key is non-zero; must NOT skip 0.0
    ground_truth = {
        "claim_id": "CLM-ZERO-01",
        "expected_total_allowable": 0.0,
        "expected_allowable_amount": 165.0,
        "expected_disposition": "DENIED",
    }
    assert detector.compare_claim(priced, ground_truth) == []


def test_discrepancy_detector_fails_closed_on_non_finite_allowables():
    detector = DiscrepancyDetector()
    priced_nan = PricedClaim(
        claim_id="CLM-NAN-01",
        total_billed=250.0,
        total_allowable=float("nan"),
        overall_disposition=ClaimLineDisposition.PAID,
        contract_id="CTR-COMM-2026",
        lines=[],
    )
    discs = detector.compare_claim(
        priced_nan,
        {"claim_id": "CLM-NAN-01", "expected_total_allowable": 165.0, "expected_disposition": "PAID"},
    )
    assert len(discs) == 1
    assert discs[0].discrepancy_type == DiscrepancyType.ALLOWABLE_MISMATCH

    priced_inf = PricedClaim(
        claim_id="CLM-INF-01",
        total_billed=250.0,
        total_allowable=float("inf"),
        overall_disposition=ClaimLineDisposition.PAID,
        contract_id="CTR-COMM-2026",
        lines=[],
    )
    discs_inf = detector.compare_claim(
        priced_inf,
        {"claim_id": "CLM-INF-01", "expected_total_allowable": float("inf"), "expected_disposition": "PAID"},
    )
    assert len(discs_inf) == 1
    assert discs_inf[0].discrepancy_type == DiscrepancyType.ALLOWABLE_MISMATCH


def test_validation_runner_fails_closed_on_uncontracted_npi_and_tracks_unverified(repo_root: Path, tmp_path: Path):
    runner = ValidationRunner(
        contracts_dir=str(repo_root / "data" / "contracts"),
        policies_dir=str(repo_root / "data" / "policies"),
    )

    # 1. Uncontracted provider NPI must fail with explicit discrepancy (no arbitrary LOB fallback)
    uncontracted_file = tmp_path / "uncontracted.json"
    uncontracted_file.write_text(json.dumps([
        {
            "claim_id": "CLM-UNCONTRACTED-1",
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "member_id": "MEM-COMM-001",
            "billing_provider_npi": "9999999999",
            "rendering_provider_npi": "9999999999",
            "principal_diagnosis": "I10",
            "total_billed_amount": 250.0,
            "expected_total_allowable": 165.0,
            "expected_disposition": "PAID",
            "lines": [{"line_number": 1, "procedure_code": "99214", "billed_amount": 250.0}],
        }
    ]), encoding="utf-8")
    res = runner.run_validation(str(uncontracted_file))
    assert res["failed_claims"] == 1
    assert res["total_discrepancies"] == 1
    assert "9999999999" in res["discrepancies"][0]["root_cause"]

    # 2. Raw X12 without ground truth must NOT claim verified parity
    x12_res = runner.run_validation(str(repo_root / "data" / "claims_x12" / "sample_837p_professional.x12"))
    assert x12_res["ground_truth_checked_claims"] == 0
    assert x12_res["unverified_claims"] == 1
    assert x12_res["ground_truth_verified"] is False
    assert x12_res["concordance_rate"] is None
    assert x12_res["total_allowable"] == 165.00


def test_audit_log_generation():
    claim = Claim(
        claim_id="CLM-AUDIT-01",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="I10",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0)],
        total_billed_amount=250.0,
    )

    priced = PricedClaim(
        claim_id="CLM-AUDIT-01",
        total_billed=250.0,
        total_allowable=165.00,
        overall_disposition=ClaimLineDisposition.PAID,
        contract_id="CTR-COMM-2026",
        lines=[
            PricedClaimLine(
                line_number=1,
                procedure_code="99214",
                billed_amount=250.0,
                allowable_amount=165.00,
                pricing_methodology=PricingMethodology.FEE_SCHEDULE,
                disposition=ClaimLineDisposition.PAID,
                contract_citations=["Section 3.1 - Standard Physician Fee Schedule"],
                audit_trail=["CPT 99214: Base rate $165.00 x 1.0 = $165.00"],
            )
        ],
    )

    gen = AuditLogGenerator()
    doc = gen.generate_claim_audit_trail(claim, priced)
    assert doc["claim_id"] == "CLM-AUDIT-01"
    assert doc["summary"]["overall_disposition"] == "PAID"
    assert len(doc["line_item_audit"]) == 1

    md = gen.format_markdown_report(doc)
    assert "### Claim Adjudication Audit Report: `CLM-AUDIT-01`" in md
    assert "Section 3.1" in md


def test_validation_runner_malformed_item_bom_and_empty_dir_override(repo_root: Path, tmp_path: Path):
    # Explicit empty dir override fails closed instead of falling back to default data/contracts
    bad_runner = ValidationRunner(contracts_dir="", policies_dir="")
    assert "dir" in bad_runner.contract_load_results["errors"]
    assert "dir" in bad_runner.policy_load_results["errors"]

    runner = ValidationRunner(
        contracts_dir=str(repo_root / "data" / "contracts"),
        policies_dir=str(repo_root / "data" / "policies"),
    )
    # Batch with UTF-8 BOM + one malformed claim dict + one valid claim must record PARSE_ERROR without crashing
    mixed_file = tmp_path / "mixed_bom.json"
    mixed_file.write_bytes(("\ufeff" + json.dumps([
        {"claim_id": "CLM-MISSING-FIELDS"},
        {
            "claim_id": "CLM-OK-1",
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "member_id": "MEM-COMM-001",
            "billing_provider_npi": "1982730192",
            "rendering_provider_npi": "1982730192",
            "principal_diagnosis": "I10",
            "total_billed_amount": 250.0,
            "expected_total_allowable": 165.0,
            "expected_disposition": "PAID",
            "lines": [{"line_number": 1, "procedure_code": "99214", "billed_amount": 250.0}],
        },
    ])).encode("utf-8"))
    res = runner.run_validation(str(mixed_file))
    assert res["total_claims"] == 2
    assert res["passed_claims"] == 1
    assert res["failed_claims"] == 1
    assert res["discrepancies"][0]["calculated_disposition"] == "PARSE_ERROR"

    # Null ground truth / null line_expectations do not crash DiscrepancyDetector
    detector = DiscrepancyDetector()
    assert detector.has_ground_truth({"expected_total_allowable": None}) is False
    priced = PricedClaim(
        claim_id="CLM-NULL-LE",
        total_billed=250.0,
        total_allowable=165.0,
        overall_disposition=ClaimLineDisposition.PAID,
        contract_id="CTR-COMM-2026",
        lines=[],
    )
    assert detector.compare_claim(
        priced,
        {"expected_total_allowable": 165.0, "expected_disposition": "PAID", "line_expectations": None},
    ) == []


def test_validation_runner_missing_files_non_dict_entries_and_loop_scope_rejection(
    repo_root: Path, tmp_path: Path
):
    runner = ValidationRunner(
        contracts_dir=str(repo_root / "data" / "contracts"),
        policies_dir=str(repo_root / "data" / "policies"),
    )

    # 1. Missing .json and .x12 files propagate FileNotFoundError (not swallowed into load_errors)
    with pytest.raises(FileNotFoundError):
        runner.run_validation(str(tmp_path / "missing_claims.json"))
    with pytest.raises(FileNotFoundError):
        runner.run_validation(str(tmp_path / "missing_claims.x12"))

    # 2. Non-dict entries, negative amounts, and X12-loop parse/scope errors fail closed with preserved claim_ids
    edge_file = tmp_path / "edge_claims.json"
    edge_file.write_text(json.dumps([
        "not-a-dict",
        123,
        {
            "claim_type": "DENTAL",
            "line_of_business": "COMMERCIAL",
            "loop_2300": {"claim_id": "CLM-LOOP-DENT-VAL", "total_charge_amount": 85.0},
            "loop_2400": [],
        },
        {
            "claim_type": "PROFESSIONAL",
            "line_of_business": "INVALID_LOB",
            "loop_2300": {"clm_01": "CLM-LOOP-BAD-VAL", "clm_02": 100.0},
            "loop_2400": [],
        },
        {
            "claim_id": "CLM-NEG-VAL",
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "member_id": "MEM-COMM-001",
            "billing_provider_npi": "1982730192",
            "rendering_provider_npi": "1982730192",
            "principal_diagnosis": "I10",
            "total_billed_amount": 250.0,
            "lines": [{"line_number": 1, "procedure_code": "99214", "billed_amount": -250.0}],
        },
    ]), encoding="utf-8")
    res = runner.run_validation(str(edge_file))
    assert res["total_claims"] == 5
    assert res["passed_claims"] == 0
    assert res["failed_claims"] == 5
    assert res["total_allowable"] == 0.0
    assert res["load_errors"] == []
    assert [d["calculated_disposition"] for d in res["discrepancies"]] == [
        "PARSE_ERROR",
        "PARSE_ERROR",
        "REJECTED",
        "PARSE_ERROR",
        "PARSE_ERROR",
    ]
    assert [d["claim_id"] for d in res["discrepancies"]] == [
        "INDEX-0",
        "INDEX-1",
        "CLM-LOOP-DENT-VAL",
        "CLM-LOOP-BAD-VAL",
        "CLM-NEG-VAL",
    ]

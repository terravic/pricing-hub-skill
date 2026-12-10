"""Test Suite for 100-Claim Golden Dataset Parity and Verification."""

from pathlib import Path
from src.verification.validation_runner import ValidationRunner


def test_100_claim_golden_dataset_parity(repo_root: Path):
    runner = ValidationRunner(
        contracts_dir=str(repo_root / "data" / "contracts"),
        policies_dir=str(repo_root / "data" / "policies"),
        allowable_tolerance=0.01,
    )

    results = runner.run_validation(str(repo_root / "data" / "golden_dataset" / "golden_claims_all.json"))

    assert results["total_claims"] == 100
    assert results["passed_claims"] == 100
    assert results["failed_claims"] == 0
    assert results["ground_truth_checked_claims"] == 100
    assert results["ground_truth_verified"] is True
    assert results["concordance_rate"] == 100.0
    assert len(results["discrepancies"]) == 0
    assert results["total_allowable"] > 0.0
    assert results["total_billed"] > results["total_allowable"]

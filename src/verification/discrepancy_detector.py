"""Automated Discrepancy Detection Engine."""

from typing import Dict, List, Any, Optional
from src.config import load_config
from src.models.pricing_models import (
    PricedClaim,
    ClaimDiscrepancy,
    DiscrepancyType,
)


class DiscrepancyDetector:
    """Compares calculated pricing results against expected ground-truth outcomes to detect variances."""

    def __init__(
        self,
        allowable_tolerance: Optional[float] = None,
        max_variance_tolerance: Optional[float] = None,
    ):
        sla_cfg = load_config().get("sla_thresholds", {})
        self.allowable_tolerance = (
            float(sla_cfg.get("allowable_tolerance_dollars", 0.01))
            if allowable_tolerance is None
            else float(allowable_tolerance)
        )
        self.max_variance_tolerance = (
            float(sla_cfg.get("max_variance_tolerance", 0.0001))
            if max_variance_tolerance is None
            else float(max_variance_tolerance)
        )

    @staticmethod
    def has_ground_truth(ground_truth: Dict[str, Any]) -> bool:
        """Returns True if ground_truth contains explicit allowable expectations."""
        return (
            "expected_total_allowable" in ground_truth
            or "expected_allowable_amount" in ground_truth
        )

    def _exceeds_tolerance(self, diff: float, expected: float) -> bool:
        if diff > self.allowable_tolerance:
            return True
        if expected > 0 and diff > 0.01 and (diff / expected) > self.max_variance_tolerance:
            return True
        return False

    def compare_claim(
        self,
        calculated: PricedClaim,
        ground_truth: Dict[str, Any],
    ) -> List[ClaimDiscrepancy]:
        """Compares a calculated PricedClaim against its ground-truth expectation."""
        discrepancies: List[ClaimDiscrepancy] = []

        if not self.has_ground_truth(ground_truth):
            return []

        raw_expected = ground_truth.get("expected_total_allowable")
        if raw_expected is None:
            raw_expected = ground_truth.get("expected_allowable_amount")
        expected_total = float(0.0 if raw_expected is None else raw_expected)
        expected_disp = str(ground_truth.get("expected_disposition", "PAID")).upper()
        calc_disp = calculated.overall_disposition.value

        # 1. Total Allowable Check
        diff = round(abs(calculated.total_allowable - expected_total), 2)
        if self._exceeds_tolerance(diff, expected_total):
            pct = round((diff / expected_total * 100.0) if expected_total > 0 else 100.0, 4)
            discrepancies.append(ClaimDiscrepancy(
                claim_id=calculated.claim_id,
                line_number=0,  # 0 indicates claim-level
                discrepancy_type=DiscrepancyType.ALLOWABLE_MISMATCH,
                expected_allowable=expected_total,
                calculated_allowable=calculated.total_allowable,
                variance_amount=diff,
                variance_percentage=pct,
                expected_disposition=expected_disp,
                calculated_disposition=calc_disp,
                root_cause=(
                    f"Total allowable discrepancy: Expected ${expected_total:,.2f} vs "
                    f"Calculated ${calculated.total_allowable:,.2f} (Delta: ${diff:,.2f})"
                ),
            ))

        # 2. Overall Disposition Check
        if calc_disp != expected_disp:
            discrepancies.append(ClaimDiscrepancy(
                claim_id=calculated.claim_id,
                line_number=0,
                discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                expected_allowable=expected_total,
                calculated_allowable=calculated.total_allowable,
                variance_amount=diff,
                variance_percentage=0.0,
                expected_disposition=expected_disp,
                calculated_disposition=calc_disp,
                root_cause=f"Overall disposition mismatch: Expected {expected_disp} but got {calc_disp}",
            ))

        # 3. Line-by-Line Checks
        line_expectations = {
            le["line_number"]: le for le in ground_truth.get("line_expectations", [])
        }

        for calc_line in calculated.lines:
            exp_line = line_expectations.get(calc_line.line_number)
            if not exp_line:
                continue

            raw_line_exp = exp_line.get("expected_allowable")
            exp_line_allowable = float(0.0 if raw_line_exp is None else raw_line_exp)
            exp_line_disp = str(exp_line.get("expected_disposition", "PAID")).upper()
            line_diff = round(abs(calc_line.allowable_amount - exp_line_allowable), 2)

            if self._exceeds_tolerance(line_diff, exp_line_allowable):
                pct = round((line_diff / exp_line_allowable * 100.0) if exp_line_allowable > 0 else 100.0, 4)
                discrepancies.append(ClaimDiscrepancy(
                    claim_id=calculated.claim_id,
                    line_number=calc_line.line_number,
                    discrepancy_type=DiscrepancyType.ALLOWABLE_MISMATCH,
                    expected_allowable=exp_line_allowable,
                    calculated_allowable=calc_line.allowable_amount,
                    variance_amount=line_diff,
                    variance_percentage=pct,
                    expected_disposition=exp_line_disp,
                    calculated_disposition=calc_line.disposition.value,
                    root_cause=(
                        f"Line {calc_line.line_number} allowable mismatch for CPT {calc_line.procedure_code}: "
                        f"Expected ${exp_line_allowable:,.2f} vs Calculated ${calc_line.allowable_amount:,.2f}"
                    ),
                ))

            if calc_line.disposition.value != exp_line_disp:
                discrepancies.append(ClaimDiscrepancy(
                    claim_id=calculated.claim_id,
                    line_number=calc_line.line_number,
                    discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                    expected_allowable=exp_line_allowable,
                    calculated_allowable=calc_line.allowable_amount,
                    variance_amount=line_diff,
                    variance_percentage=0.0,
                    expected_disposition=exp_line_disp,
                    calculated_disposition=calc_line.disposition.value,
                    root_cause=(
                        f"Line {calc_line.line_number} disposition mismatch: "
                        f"Expected {exp_line_disp} but got {calc_line.disposition.value}"
                    ),
                ))

        return discrepancies

"""Automated Discrepancy Detection Engine."""

import math
from typing import Dict, List, Any, Optional
from src.config import get_sla_threshold
from src.models.pricing_models import (
    PricedClaim,
    ClaimDiscrepancy,
    DiscrepancyType,
)

CLAIM_LEVEL_LINE_NUMBER = 0


def _build_discrepancy(
    *,
    claim_id: str,
    line_number: int,
    discrepancy_type: DiscrepancyType,
    expected_allowable: float,
    calculated_allowable: float,
    variance_amount: float,
    variance_percentage: float,
    expected_disp: str,
    calculated_disp: str,
    root_cause: str,
) -> ClaimDiscrepancy:
    return ClaimDiscrepancy(
        claim_id=claim_id,
        line_number=line_number,
        discrepancy_type=discrepancy_type,
        expected_allowable=expected_allowable,
        calculated_allowable=calculated_allowable,
        variance_amount=variance_amount,
        variance_percentage=variance_percentage,
        expected_disposition=expected_disp,
        calculated_disposition=calculated_disp,
        root_cause=root_cause,
    )


class DiscrepancyDetector:
    """Compares calculated pricing results against expected ground-truth outcomes to detect variances."""

    def __init__(
        self,
        allowable_tolerance: Optional[float] = None,
        max_variance_tolerance: Optional[float] = None,
    ):
        self.allowable_tolerance = get_sla_threshold(
            "allowable_tolerance_dollars", 0.01, allowable_tolerance
        )
        self.max_variance_tolerance = get_sla_threshold(
            "max_variance_tolerance", 0.0001, max_variance_tolerance
        )

    @staticmethod
    def has_ground_truth(ground_truth: Dict[str, Any]) -> bool:
        """Returns True if ground_truth contains explicit non-null allowable expectations."""
        return (
            ground_truth.get("expected_total_allowable") is not None
            or ground_truth.get("expected_allowable_amount") is not None
        )

    @staticmethod
    def extract_expected_allowable(ground_truth: Dict[str, Any]) -> float:
        """Extracts expected claim allowable using explicit `is None` checks so 0.0 is preserved."""
        raw_expected = ground_truth.get("expected_total_allowable")
        if raw_expected is None:
            raw_expected = ground_truth.get("expected_allowable_amount")
        return float(0.0 if raw_expected is None else raw_expected)

    def _exceeds_tolerance(self, diff: float, expected: float) -> bool:
        if not math.isfinite(diff) or not math.isfinite(expected):
            return True
        if diff > self.allowable_tolerance:
            return True
        # Ignore 1-cent rounding noise on relative variance when allowable_tolerance is widened above $0.01.
        return expected > 0 and diff > 0.01 and (diff / expected) > self.max_variance_tolerance

    def _check_level(
        self,
        *,
        claim_id: str,
        line_number: int,
        expected_allowable: float,
        calculated_allowable: float,
        expected_disp: str,
        calculated_disp: str,
        scope_label: str,
        allowable_reason_prefix: str,
        include_delta_suffix: bool = False,
    ) -> List[ClaimDiscrepancy]:
        found: List[ClaimDiscrepancy] = []
        diff = round(abs(calculated_allowable - expected_allowable), 2)
        if self._exceeds_tolerance(diff, expected_allowable):
            pct = round((diff / expected_allowable * 100.0) if expected_allowable > 0 else 100.0, 4)
            delta_suffix = f" (Delta: ${diff:,.2f})" if include_delta_suffix else ""
            reason = (
                f"{allowable_reason_prefix}: Expected ${expected_allowable:,.2f} vs "
                f"Calculated ${calculated_allowable:,.2f}{delta_suffix}"
            )
            found.append(_build_discrepancy(
                claim_id=claim_id,
                line_number=line_number,
                discrepancy_type=DiscrepancyType.ALLOWABLE_MISMATCH,
                expected_allowable=expected_allowable,
                calculated_allowable=calculated_allowable,
                variance_amount=diff,
                variance_percentage=pct,
                expected_disp=expected_disp,
                calculated_disp=calculated_disp,
                root_cause=reason,
            ))

        if calculated_disp != expected_disp:
            found.append(_build_discrepancy(
                claim_id=claim_id,
                line_number=line_number,
                discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                expected_allowable=expected_allowable,
                calculated_allowable=calculated_allowable,
                variance_amount=diff,
                variance_percentage=0.0,
                expected_disp=expected_disp,
                calculated_disp=calculated_disp,
                root_cause=f"{scope_label} disposition mismatch: Expected {expected_disp} but got {calculated_disp}",
            ))
        return found

    def compare_claim(
        self,
        calculated: PricedClaim,
        ground_truth: Dict[str, Any],
    ) -> List[ClaimDiscrepancy]:
        """Compares a calculated PricedClaim against its ground-truth expectation."""
        if not self.has_ground_truth(ground_truth):
            return []

        discrepancies = self._check_level(
            claim_id=calculated.claim_id,
            line_number=CLAIM_LEVEL_LINE_NUMBER,
            expected_allowable=self.extract_expected_allowable(ground_truth),
            calculated_allowable=calculated.total_allowable,
            expected_disp=str(ground_truth.get("expected_disposition", "PAID")).upper(),
            calculated_disp=calculated.overall_disposition.value,
            scope_label="Overall",
            allowable_reason_prefix="Total allowable discrepancy",
            include_delta_suffix=True,
        )

        raw_line_exps = ground_truth.get("line_expectations") or []
        line_expectations = {
            le["line_number"]: le for le in raw_line_exps if isinstance(le, dict) and "line_number" in le
        }
        for calc_line in calculated.lines:
            exp_line = line_expectations.get(calc_line.line_number)
            if not exp_line:
                continue
            raw_line_exp = exp_line.get("expected_allowable")
            discrepancies.extend(self._check_level(
                claim_id=calculated.claim_id,
                line_number=calc_line.line_number,
                expected_allowable=float(0.0 if raw_line_exp is None else raw_line_exp),
                calculated_allowable=calc_line.allowable_amount,
                expected_disp=str(exp_line.get("expected_disposition", "PAID")).upper(),
                calculated_disp=calc_line.disposition.value,
                scope_label=f"Line {calc_line.line_number}",
                allowable_reason_prefix=f"Line {calc_line.line_number} allowable mismatch for CPT {calc_line.procedure_code}",
            ))

        return discrepancies

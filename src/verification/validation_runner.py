"""Batch Claim Validation Runner for Parity and Concordance Measurement."""

from dataclasses import dataclass
import json
import os
import time
from typing import Dict, Iterator, List, Any, Optional, Tuple
from src.config import resolve_data_path
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.ingestion.x12_claim_loader import X12ClaimLoader
from src.models.claim_models import Claim
from src.pricing_engine.pricing_router import PricingRouter
from src.verification.discrepancy_detector import CLAIM_LEVEL_LINE_NUMBER, DiscrepancyDetector
from src.verification.audit_log_generator import AuditLogGenerator
from src.models.pricing_models import ClaimDiscrepancy, DiscrepancyType, PricedClaim

# Captures claim #1 (fallback for small batches) and claim #6 (multi-line MPPR in golden dataset) for CLI audit output.
_SAMPLE_AUDIT_SLOTS = (0, 5)
_DISP_REJECTED = "REJECTED"
_DISP_VALID_CLAIM = "VALID_CLAIM"
_DISP_PARSE_ERROR = "PARSE_ERROR"
_DISP_UNCONTRACTED = "UNCONTRACTED"


@dataclass(frozen=True, slots=True)
class _ClaimInput:
    claim: Optional[Claim] = None
    ground_truth: Optional[Dict[str, Any]] = None
    error_discrepancy: Optional[ClaimDiscrepancy] = None


def _make_error_discrepancy(
    claim_id: str,
    discrepancy_type: DiscrepancyType,
    expected_disposition: str,
    calculated_disposition: str,
    root_cause: str,
    expected_allowable: float = 0.0,
    variance_percentage: float = 0.0,
) -> ClaimDiscrepancy:
    return ClaimDiscrepancy(
        claim_id=claim_id,
        line_number=CLAIM_LEVEL_LINE_NUMBER,
        discrepancy_type=discrepancy_type,
        expected_allowable=expected_allowable,
        calculated_allowable=0.0,
        variance_amount=expected_allowable,
        variance_percentage=variance_percentage,
        expected_disposition=expected_disposition,
        calculated_disposition=calculated_disposition,
        root_cause=root_cause,
    )


def _scope_rejection_discrepancy(claim_id: str, reason: Optional[str]) -> ClaimDiscrepancy:
    return _make_error_discrepancy(
        claim_id=claim_id,
        discrepancy_type=DiscrepancyType.SCOPE_REJECTION,
        expected_disposition=_DISP_REJECTED,
        calculated_disposition=_DISP_REJECTED,
        root_cause=f"Scope rejection: {reason}",
    )


def _compute_concordance_rate(
    ground_truth_checked: int,
    passed: int,
    failed: int,
) -> Optional[float]:
    if ground_truth_checked > 0:
        # Includes scope, parse, and uncontracted failures alongside ground-truth mismatches.
        return round(passed / (passed + failed) * 100.0, 2)
    return 0.0 if failed > 0 else None


class ValidationRunner:
    """Orchestrates end-to-end allowable verification across golden datasets and trial batches."""

    def __init__(
        self,
        contracts_dir: Optional[str] = None,
        policies_dir: Optional[str] = None,
        allowable_tolerance: Optional[float] = None,
        max_variance_tolerance: Optional[float] = None,
    ):
        resolved_contracts = resolve_data_path("contracts") if contracts_dir is None else contracts_dir
        resolved_policies = resolve_data_path("policies") if policies_dir is None else policies_dir

        self.contract_parser = ContractParser()
        self.contract_load_results = self.contract_parser.load_directory(resolved_contracts)

        self.policy_parser = PolicyParser()
        self.policy_load_results = self.policy_parser.load_directory(resolved_policies)

        self.claim_loader = X12ClaimLoader()
        self.router = PricingRouter()
        self.detector = DiscrepancyDetector(
            allowable_tolerance=allowable_tolerance,
            max_variance_tolerance=max_variance_tolerance,
        )
        self.audit_gen = AuditLogGenerator()
        self.last_sample_result: Optional[Tuple[Claim, Optional[PricedClaim]]] = None

    def _iter_claim_inputs(
        self,
        claims_file_path: str,
        load_errors: List[str],
    ) -> Iterator[_ClaimInput]:
        """Streams parsed claim inputs without materializing raw X12 batches into RAM."""
        if claims_file_path.lower().endswith((".x12", ".edi")):
            try:
                for claim, reason in self.claim_loader.iter_raw_x12_claims(claims_file_path):
                    if reason is not None:
                        yield _ClaimInput(error_discrepancy=_scope_rejection_discrepancy(claim.claim_id, reason))
                    else:
                        yield _ClaimInput(claim=claim)
            except Exception as exc:
                load_errors.append(f"Failed to parse raw X12 file: {exc}")
            return

        with open(claims_file_path, "r", encoding="utf-8-sig") as f:
            raw_claims = json.load(f)
        if isinstance(raw_claims, dict):
            raw_claims = [raw_claims]
        elif not isinstance(raw_claims, list):
            raise ValueError(f"Claims JSON must be an object or array, got {type(raw_claims).__name__}")

        for idx, raw in enumerate(raw_claims):
            if not isinstance(raw, dict):
                yield _ClaimInput(error_discrepancy=_make_error_discrepancy(
                    claim_id=f"INDEX-{idx}",
                    discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                    expected_disposition=_DISP_VALID_CLAIM,
                    calculated_disposition=_DISP_PARSE_ERROR,
                    root_cause=f"Claim item at index {idx} must be a JSON object, got {type(raw).__name__}",
                ))
                continue
            try:
                claim, err = self.claim_loader.load_claim_from_dict(raw)
            except (KeyError, TypeError, ValueError) as exc:
                claim_id = str(raw.get("claim_id") or f"INDEX-{idx}")
                yield _ClaimInput(error_discrepancy=_make_error_discrepancy(
                    claim_id=claim_id,
                    discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                    expected_disposition=_DISP_VALID_CLAIM,
                    calculated_disposition=_DISP_PARSE_ERROR,
                    root_cause=f"Failed to parse claim {claim_id}: {exc}",
                ))
                continue
            if not claim:
                yield _ClaimInput(
                    error_discrepancy=_scope_rejection_discrepancy(raw.get("claim_id", "UNKNOWN"), err)
                )
                continue
            yield _ClaimInput(claim=claim, ground_truth=raw)

    def _make_uncontracted_discrepancy(
        self,
        claim: Claim,
        ground_truth: Optional[Dict[str, Any]],
    ) -> ClaimDiscrepancy:
        expected_allowable = self.detector.extract_expected_allowable(ground_truth) if ground_truth is not None else 0.0
        expected_disp = str(ground_truth.get("expected_disposition", "PAID")).upper() if ground_truth is not None else "PAID"
        return _make_error_discrepancy(
            claim_id=claim.claim_id,
            discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
            expected_disposition=expected_disp,
            calculated_disposition=_DISP_UNCONTRACTED,
            expected_allowable=expected_allowable,
            variance_percentage=100.0 if expected_allowable else 0.0,
            root_cause=(
                f"No contracted rate card found for provider NPI '{claim.billing_provider_npi}' "
                f"under LOB '{claim.line_of_business.value}'."
            ),
        )

    def run_validation(self, claims_file_path: str) -> Dict[str, Any]:
        """Runs batch verification against a claims dataset (with or without ground-truth expectations)."""
        start_time = time.perf_counter()
        self.last_sample_result = None
        total_claims = 0
        valid_claim_idx = 0
        passed_claims = 0
        failed_claims = 0
        ground_truth_checked_claims = 0
        unverified_claims = 0
        all_discrepancies: List[ClaimDiscrepancy] = []
        load_errors: List[str] = []
        total_billed = 0.0
        total_allowable = 0.0

        if not os.path.exists(claims_file_path):
            raise FileNotFoundError(f"Claims file not found: {claims_file_path}")

        policy_index = self.router.mod_eval.compile_policies(self.policy_parser.policies.values())

        for item in self._iter_claim_inputs(claims_file_path, load_errors):
            total_claims += 1
            if item.error_discrepancy is not None:
                failed_claims += 1
                all_discrepancies.append(item.error_discrepancy)
                continue

            claim = item.claim
            raw = item.ground_truth
            sample_slot = valid_claim_idx
            valid_claim_idx += 1

            # Strict fail-closed contract resolution (no arbitrary LOB fallback for uncontracted NPIs)
            contract = self.contract_parser.get_contract_for_provider(
                claim.billing_provider_npi,
                lob=claim.line_of_business,
            )
            if not contract:
                if sample_slot in _SAMPLE_AUDIT_SLOTS:
                    self.last_sample_result = (claim, None)
                failed_claims += 1
                all_discrepancies.append(self._make_uncontracted_discrepancy(claim, raw))
                continue

            priced = self.router.price_claim(claim, contract, _policy_index=policy_index)
            if sample_slot in _SAMPLE_AUDIT_SLOTS:
                self.last_sample_result = (claim, priced)
            total_billed += priced.total_billed
            total_allowable += priced.total_allowable

            if raw is None or not self.detector.has_ground_truth(raw):
                unverified_claims += 1
                continue

            ground_truth_checked_claims += 1
            discrepancies = self.detector.compare_claim(priced, raw)
            if not discrepancies:
                passed_claims += 1
            else:
                failed_claims += 1
                all_discrepancies.extend(discrepancies)

        concordance_rate = _compute_concordance_rate(
            ground_truth_checked_claims, passed_claims, failed_claims
        )
        elapsed_sec = round(time.perf_counter() - start_time, 3)

        return {
            "total_claims": total_claims,
            "passed_claims": passed_claims,
            "failed_claims": failed_claims,
            "ground_truth_checked_claims": ground_truth_checked_claims,
            "unverified_claims": unverified_claims,
            "ground_truth_verified": ground_truth_checked_claims > 0 and failed_claims == 0 and not load_errors,
            "concordance_rate": concordance_rate,
            "total_billed": round(total_billed, 2),
            "total_allowable": round(total_allowable, 2),
            "total_discrepancies": len(all_discrepancies),
            "discrepancies": [d.to_dict() for d in all_discrepancies],
            "load_errors": load_errors,
            "elapsed_seconds": elapsed_sec,
        }

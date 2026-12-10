"""Batch Claim Validation Runner for Parity and Concordance Measurement."""

import json
import os
import time
from typing import Dict, List, Any, Optional
from src.config import resolve_data_path
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.ingestion.x12_claim_loader import X12ClaimLoader
from src.pricing_engine.pricing_router import PricingRouter
from src.verification.discrepancy_detector import DiscrepancyDetector
from src.verification.audit_log_generator import AuditLogGenerator
from src.models.pricing_models import ClaimDiscrepancy, DiscrepancyType


class ValidationRunner:
    """Orchestrates end-to-end allowable verification across golden datasets and trial batches."""

    def __init__(
        self,
        contracts_dir: Optional[str] = None,
        policies_dir: Optional[str] = None,
        allowable_tolerance: Optional[float] = None,
        max_variance_tolerance: Optional[float] = None,
    ):
        resolved_contracts = contracts_dir or resolve_data_path("contracts")
        resolved_policies = policies_dir or resolve_data_path("policies")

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

    def run_validation(self, claims_file_path: str) -> Dict[str, Any]:
        """Runs batch verification against a claims dataset (with or without ground-truth expectations)."""
        start_time = time.time()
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

        if claims_file_path.lower().endswith((".x12", ".edi")):
            loaded_claims, rejected_list, x12_errs = self.claim_loader.load_claims_file(claims_file_path)
            load_errors.extend(x12_errs)
            raw_claims = [c.to_dict() for c in loaded_claims]
            for rej in rejected_list:
                failed_claims += 1
                all_discrepancies.append(ClaimDiscrepancy(
                    claim_id=rej.get("claim_id", "UNKNOWN"),
                    line_number=0,
                    discrepancy_type=DiscrepancyType.SCOPE_REJECTION,
                    expected_allowable=0.0,
                    calculated_allowable=0.0,
                    variance_amount=0.0,
                    variance_percentage=0.0,
                    expected_disposition="REJECTED",
                    calculated_disposition="REJECTED",
                    root_cause=f"Scope rejection: {rej.get('reason')}",
                ))
        else:
            with open(claims_file_path, "r", encoding="utf-8") as f:
                raw_claims = json.load(f)
            if isinstance(raw_claims, dict):
                raw_claims = [raw_claims]
            elif not isinstance(raw_claims, list):
                raise ValueError(f"Claims JSON must be an object or array, got {type(raw_claims).__name__}")

        total_claims = len(raw_claims) + len(all_discrepancies)
        policies = list(self.policy_parser.policies.values())

        for idx, raw in enumerate(raw_claims):
            if not isinstance(raw, dict):
                failed_claims += 1
                all_discrepancies.append(ClaimDiscrepancy(
                    claim_id=f"INDEX-{idx}",
                    line_number=0,
                    discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                    expected_allowable=0.0,
                    calculated_allowable=0.0,
                    variance_amount=0.0,
                    variance_percentage=0.0,
                    expected_disposition="VALID_CLAIM",
                    calculated_disposition="PARSE_ERROR",
                    root_cause=f"Claim item at index {idx} must be a JSON object, got {type(raw).__name__}",
                ))
                continue

            claim, err = self.claim_loader.load_claim_from_dict(raw)
            if not claim:
                failed_claims += 1
                all_discrepancies.append(ClaimDiscrepancy(
                    claim_id=raw.get("claim_id", "UNKNOWN"),
                    line_number=0,
                    discrepancy_type=DiscrepancyType.SCOPE_REJECTION,
                    expected_allowable=0.0,
                    calculated_allowable=0.0,
                    variance_amount=0.0,
                    variance_percentage=0.0,
                    expected_disposition="REJECTED",
                    calculated_disposition="REJECTED",
                    root_cause=f"Scope rejection: {err}",
                ))
                continue

            # Strict fail-closed contract resolution (no arbitrary LOB fallback for uncontracted NPIs)
            contract = self.contract_parser.get_contract_for_provider(
                claim.billing_provider_npi,
                lob=claim.line_of_business,
            )
            if not contract:
                failed_claims += 1
                all_discrepancies.append(ClaimDiscrepancy(
                    claim_id=claim.claim_id,
                    line_number=0,
                    discrepancy_type=DiscrepancyType.DISPOSITION_MISMATCH,
                    expected_allowable=float(raw.get("expected_total_allowable") or 0.0),
                    calculated_allowable=0.0,
                    variance_amount=float(raw.get("expected_total_allowable") or 0.0),
                    variance_percentage=100.0 if raw.get("expected_total_allowable") else 0.0,
                    expected_disposition=str(raw.get("expected_disposition", "PAID")).upper(),
                    calculated_disposition="UNCONTRACTED",
                    root_cause=(
                        f"No contracted rate card found for provider NPI '{claim.billing_provider_npi}' "
                        f"under LOB '{claim.line_of_business.value}'."
                    ),
                ))
                continue

            priced = self.router.price_claim(claim, contract, policies)
            total_billed += priced.total_billed
            total_allowable += priced.total_allowable

            if not self.detector.has_ground_truth(raw):
                unverified_claims += 1
                continue

            ground_truth_checked_claims += 1
            discrepancies = self.detector.compare_claim(priced, raw)
            if not discrepancies:
                passed_claims += 1
            else:
                failed_claims += 1
                all_discrepancies.extend(discrepancies)

        if ground_truth_checked_claims > 0:
            denom = ground_truth_checked_claims + (failed_claims - (ground_truth_checked_claims - passed_claims))
            concordance_rate: Optional[float] = round((passed_claims / denom * 100.0) if denom > 0 else 0.0, 2)
        elif failed_claims > 0:
            concordance_rate = 0.0
        else:
            concordance_rate = None

        elapsed_sec = round(time.time() - start_time, 3)

        return {
            "total_claims": total_claims,
            "passed_claims": passed_claims,
            "failed_claims": failed_claims,
            "ground_truth_checked_claims": ground_truth_checked_claims,
            "unverified_claims": unverified_claims,
            "ground_truth_verified": ground_truth_checked_claims > 0 and failed_claims == 0,
            "concordance_rate": concordance_rate,
            "total_billed": round(total_billed, 2),
            "total_allowable": round(total_allowable, 2),
            "total_discrepancies": len(all_discrepancies),
            "discrepancies": [d.to_dict() for d in all_discrepancies],
            "load_errors": load_errors,
            "elapsed_seconds": elapsed_sec,
        }

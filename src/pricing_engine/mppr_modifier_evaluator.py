"""Evaluator for Modifiers (-25, -26, -TC, -51), MPPR, Bundling, Timely Filing, and Medical Necessity."""

from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple, Set
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness
from src.models.contract_models import ContractRateCard, PricingMethodology
from src.models.policy_models import PolicyRule, PolicyType, RuleAction
from src.models.pricing_models import ClaimLineDisposition

_DEFAULT_SURGICAL_CODES: Set[str] = {"29881", "29882", "45378", "45380"}
_NON_SURGICAL_EXCLUSIONS: Set[str] = {"36415"}
_DEFAULT_EM_CODES: Set[str] = {"99213", "99214", "99215"}


class MPPRModifierEvaluator:
    """Evaluates clinical and procedural modifiers, multi-procedure reductions, and policy edits."""

    def __init__(self):
        pass

    def _resolve_timely_filing_rule(
        self,
        claim: Claim,
        policies: Optional[List[PolicyRule]] = None,
    ) -> Tuple[int, str]:
        """Resolves timely filing day limit and citation from policies or LOB defaults."""
        default_limits = {
            LineOfBusiness.COMMERCIAL: 90,
            LineOfBusiness.MEDICARE: 365,
            LineOfBusiness.MEDICAID: 180,
        }
        limit_days = default_limits.get(claim.line_of_business, 90)
        citation = "PAYER-RP-003, Paragraph 1.2"

        if policies:
            matching_types = {
                LineOfBusiness.COMMERCIAL: {PolicyType.COMMERCIAL_REIMBURSEMENT},
                LineOfBusiness.MEDICAID: {PolicyType.MEDICAID_POLICY},
                LineOfBusiness.MEDICARE: {PolicyType.CMS_NCD, PolicyType.CMS_LCD},
            }.get(claim.line_of_business, set())
            for pol in policies:
                if pol.timely_filing_limit_days is not None and pol.policy_type in matching_types:
                    limit_days = int(pol.timely_filing_limit_days)
                    citation = f"{pol.policy_id}, {pol.paragraph_id}"
                    break

        return limit_days, citation

    def check_timely_filing(
        self,
        claim: Claim,
        contract: ContractRateCard,
        policies: Optional[List[PolicyRule]] = None,
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """Checks if the claim filing date violates timely filing limits. Fails closed on bad dates."""
        limit_days, citation = self._resolve_timely_filing_rule(claim, policies)

        if not claim.lines:
            return False, "Claim contains no service lines for timely filing validation.", citation

        try:
            service_dates = [datetime.strptime(line.service_date, "%Y-%m-%d") for line in claim.lines]
            dt_filing = datetime.strptime(claim.filing_date, "%Y-%m-%d")
        except (ValueError, TypeError) as exc:
            return False, f"Invalid service or filing date: {exc}", citation

        earliest_service = min(service_dates)
        diff_days = (dt_filing - earliest_service).days
        if diff_days > limit_days:
            return (
                False,
                f"Claim filed {diff_days} days after service (limit: {limit_days} days).",
                citation,
            )

        return True, None, None

    def check_contract_effective_dates(
        self,
        line: ClaimLine,
        contract: ContractRateCard,
    ) -> Tuple[bool, Optional[str]]:
        """Verifies a claim line's service_date falls within the contract's active effective window."""
        try:
            svc_dt = datetime.strptime(line.service_date, "%Y-%m-%d")
            eff_start = datetime.strptime(contract.effective_start, "%Y-%m-%d")
            eff_end = datetime.strptime(contract.effective_end, "%Y-%m-%d")
        except (ValueError, TypeError) as exc:
            return False, f"Invalid date for contract effective window check: {exc}"

        if not (eff_start <= svc_dt <= eff_end):
            return (
                False,
                f"Service date {line.service_date} is outside contract {contract.contract_id} "
                f"effective window ({contract.effective_start} to {contract.effective_end}).",
            )
        return True, None

    def check_high_dollar_threshold(self, claim: Claim) -> bool:
        """Flags high-dollar facility encounters exceeding $100,000 for manual clinician review."""
        return claim.claim_type == ClaimType.FACILITY and claim.total_billed_amount > 100000.0

    def _is_surgical_code(
        self,
        procedure_code: str,
        policies: Optional[List[PolicyRule]] = None,
    ) -> bool:
        if procedure_code in _NON_SURGICAL_EXCLUSIONS:
            return False
        if procedure_code in _DEFAULT_SURGICAL_CODES:
            return True
        if policies:
            for pol in policies:
                if pol.rule_action == RuleAction.REDUCE_50 and procedure_code in pol.target_procedure_codes:
                    return True
        if procedure_code.isdigit() and len(procedure_code) == 5:
            num = int(procedure_code)
            return 10000 <= num <= 69999
        return False

    def evaluate_surgical_mppr(
        self,
        claim: Claim,
        contract: ContractRateCard,
        policies: Optional[List[PolicyRule]] = None,
    ) -> Dict[int, Dict[str, Any]]:
        """Identifies multiple surgical procedures and calculates MPPR rankings and rates."""
        surgical_lines: List[Tuple[ClaimLine, float]] = []

        for line in claim.lines:
            if self._is_surgical_code(line.procedure_code, policies):
                base_fs = contract.fee_schedule.get(line.procedure_code, 0.0)
                if base_fs > 0:
                    surgical_lines.append((line, base_fs))

        if len(surgical_lines) <= 1:
            return {}

        mppr_rule = contract.mppr_rule
        policy_citation = "PAYER-RP-042, Paragraph 4.1"
        if policies:
            for pol in policies:
                if pol.rule_action == RuleAction.REDUCE_50:
                    policy_citation = f"{pol.policy_id}, {pol.paragraph_id}"
                    break
        contract_citation = contract.contract_clauses.get(
            "Section 5.1", "Section 5.1 - Multiple Procedure Reductions"
        )

        mppr_results: Dict[int, Dict[str, Any]] = {}
        lines_with_mod51 = [s_line.line_number for s_line, _ in surgical_lines if "51" in s_line.modifiers]

        if lines_with_mod51:
            secondary_rank = 2
            for s_line, base_rate in surgical_lines:
                if s_line.line_number in lines_with_mod51:
                    pct = mppr_rule.secondary_percentage if secondary_rank == 2 else mppr_rule.tertiary_percentage
                    mppr_results[s_line.line_number] = {
                        "is_mppr": True,
                        "rank": secondary_rank,
                        "percentage": pct,
                        "allowable": round(base_rate * s_line.units * pct, 2),
                        "methodology": PricingMethodology.MPPR_SURGICAL,
                        "policy_citation": policy_citation,
                        "contract_citation": contract_citation,
                    }
                    secondary_rank += 1
                else:
                    pct = mppr_rule.primary_percentage
                    mppr_results[s_line.line_number] = {
                        "is_mppr": pct != 1.0,
                        "rank": 1,
                        "percentage": pct,
                        "allowable": round(base_rate * s_line.units * pct, 2),
                        "methodology": PricingMethodology.MPPR_SURGICAL if pct != 1.0 else PricingMethodology.FEE_SCHEDULE,
                        "policy_citation": policy_citation,
                        "contract_citation": contract_citation,
                    }
            return mppr_results

        # Fallback: Sort surgical lines descending by base fee schedule rate
        surgical_lines.sort(key=lambda x: x[1], reverse=True)

        for rank, (s_line, base_rate) in enumerate(surgical_lines):
            if rank == 0:
                pct = mppr_rule.primary_percentage
                mppr_results[s_line.line_number] = {
                    "is_mppr": pct != 1.0,
                    "rank": 1,
                    "percentage": pct,
                    "allowable": round(base_rate * s_line.units * pct, 2),
                    "methodology": PricingMethodology.MPPR_SURGICAL if pct != 1.0 else PricingMethodology.FEE_SCHEDULE,
                    "policy_citation": policy_citation,
                    "contract_citation": contract_citation,
                }
            else:
                pct = mppr_rule.secondary_percentage if rank == 1 else mppr_rule.tertiary_percentage
                mppr_results[s_line.line_number] = {
                    "is_mppr": True,
                    "rank": rank + 1,
                    "percentage": pct,
                    "allowable": round(base_rate * s_line.units * pct, 2),
                    "methodology": PricingMethodology.MPPR_SURGICAL,
                    "policy_citation": policy_citation,
                    "contract_citation": contract_citation,
                }

        return mppr_results

    def evaluate_modifier_25(
        self,
        claim: Claim,
        line: ClaimLine,
        policies: Optional[List[PolicyRule]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Enforces PAYER-RP-109: same-day E&M billed with a surgical procedure requires Modifier -25."""
        em_codes = set(_DEFAULT_EM_CODES)
        citation = "PAYER-RP-109, Paragraph 3.2"
        carc = "CO-16"

        if policies:
            for pol in policies:
                if "25" in pol.required_modifiers:
                    em_codes.update(pol.target_procedure_codes)
                    citation = f"{pol.policy_id}, {pol.paragraph_id}"
                    carc = pol.denial_carc or "CO-16"
                    break

        if line.procedure_code not in em_codes or "25" in (line.modifiers or []):
            return None

        has_same_day_surgery = any(
            other.line_number != line.line_number
            and other.service_date == line.service_date
            and self._is_surgical_code(other.procedure_code, policies)
            for other in claim.lines
        )
        if not has_same_day_surgery:
            return None

        return {
            "passed": False,
            "allowable": 0.00,
            "disposition": ClaimLineDisposition.DENIED,
            "carc_code": carc,
            "description": (
                f"Same-day E&M procedure {line.procedure_code} billed with surgical procedure "
                "without required Modifier -25."
            ),
            "policy_citation": citation,
        }

    def evaluate_bundling_edits(
        self,
        claim: Claim,
        policies: Optional[List[PolicyRule]] = None,
    ) -> Dict[int, Dict[str, Any]]:
        """Checks for incidental or bundled codes (e.g., CPT 99000 under PAYER-RP-018)."""
        bundled_rules: Dict[str, Tuple[str, str]] = {
            "99000": ("CO-97", "PAYER-RP-018, Paragraph 5.1"),
        }
        if policies:
            for pol in policies:
                if pol.rule_action == RuleAction.DENY and pol.denial_carc == "CO-97":
                    for code in pol.target_procedure_codes:
                        bundled_rules[code] = (pol.denial_carc, f"{pol.policy_id}, {pol.paragraph_id}")

        bundling_results: Dict[int, Dict[str, Any]] = {}
        for line in claim.lines:
            if line.procedure_code in bundled_rules:
                carc, citation = bundled_rules[line.procedure_code]
                bundling_results[line.line_number] = {
                    "bundled": True,
                    "allowable": 0.00,
                    "disposition": ClaimLineDisposition.DENIED,
                    "carc_code": carc,
                    "description": "Bundled incidental service; payment included in primary procedure.",
                    "policy_citation": citation,
                }

        return bundling_results

    def evaluate_medical_necessity(self, claim: Claim, line: ClaimLine, policies: List[PolicyRule]) -> Optional[Dict[str, Any]]:
        """Verifies clinical indications against CMS LCD/NCD policies."""
        for pol in policies:
            if line.procedure_code in pol.target_procedure_codes:
                if pol.required_diagnosis_codes:
                    all_claim_diags = [claim.principal_diagnosis] + claim.secondary_diagnoses
                    matched = any(diag in pol.required_diagnosis_codes for diag in all_claim_diags)
                    if not matched:
                        return {
                            "passed": False,
                            "allowable": 0.00,
                            "disposition": ClaimLineDisposition.DENIED,
                            "carc_code": pol.denial_carc or "CO-16",
                            "description": f"Diagnosis does not meet medical necessity under {pol.policy_id}.",
                            "policy_citation": f"{pol.policy_id}, {pol.paragraph_id}",
                        }
        return None

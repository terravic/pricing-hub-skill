"""Evaluator for Modifiers (-25, -26, -TC, -51), MPPR, Bundling, Timely Filing, and Medical Necessity."""

from dataclasses import dataclass
from datetime import date
from typing import Dict, FrozenSet, Iterable, List, Any, Optional, Tuple, Set
from src.config import parse_iso_date
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness
from src.models.contract_models import ContractRateCard, MPPRRule, PricingMethodology
from src.models.policy_models import PolicyRule, PolicyType, RuleAction
from src.models.pricing_models import ClaimLineDisposition

CARC_MISSING_INFO = "CO-16"
CARC_TIMELY_FILING = "CO-29"
CARC_BUNDLED = "CO-97"

_DEFAULT_SURGICAL_CODES: FrozenSet[str] = frozenset({"29881", "29882", "45378", "45380"})
_NON_SURGICAL_EXCLUSIONS: FrozenSet[str] = frozenset({"36415"})
_DEFAULT_EM_CODES: FrozenSet[str] = frozenset({"99213", "99214", "99215"})
_DEFAULT_MOD25_CITATION = "PAYER-RP-109, Paragraph 3.2"
_DEFAULT_MPPR_CITATION = "PAYER-RP-042, Paragraph 4.1"
_DEFAULT_TIMELY_CITATION = "PAYER-RP-003, Paragraph 1.2"
_DEFAULT_BUNDLED_RULES: Dict[str, Tuple[str, str]] = {
    "99000": (CARC_BUNDLED, "PAYER-RP-018, Paragraph 5.1"),
}

_TIMELY_FILING_DEFAULT_LIMITS: Dict[LineOfBusiness, int] = {
    LineOfBusiness.COMMERCIAL: 90,
    LineOfBusiness.MEDICARE: 365,
    LineOfBusiness.MEDICAID: 180,
}

_POLICY_TYPE_TO_LOBS: Dict[PolicyType, Tuple[LineOfBusiness, ...]] = {
    PolicyType.COMMERCIAL_REIMBURSEMENT: (LineOfBusiness.COMMERCIAL,),
    PolicyType.MEDICAID_POLICY: (LineOfBusiness.MEDICAID,),
    PolicyType.CMS_NCD: (LineOfBusiness.MEDICARE,),
    PolicyType.CMS_LCD: (LineOfBusiness.MEDICARE,),
}


def _is_surgical_code(procedure_code: str, reduce_50_codes: FrozenSet[str]) -> bool:
    if procedure_code in _NON_SURGICAL_EXCLUSIONS:
        return False
    if procedure_code in _DEFAULT_SURGICAL_CODES or procedure_code in reduce_50_codes:
        return True
    return len(procedure_code) == 5 and procedure_code.isdigit() and 10000 <= int(procedure_code) <= 69999


def _rank_surgical_lines(surgical_lines: List[Tuple[ClaimLine, float]]) -> List[Tuple[ClaimLine, float, int]]:
    mod51_line_nums = {s_line.line_number for s_line, _ in surgical_lines if "51" in s_line.modifiers}
    if not mod51_line_nums:
        ordered = sorted(surgical_lines, key=lambda x: x[1], reverse=True)
        return [(s_line, base_rate, idx) for idx, (s_line, base_rate) in enumerate(ordered, start=1)]

    ranked: List[Tuple[ClaimLine, float, int]] = []
    secondary_rank = 2
    for s_line, base_rate in surgical_lines:
        if s_line.line_number in mod51_line_nums:
            ranked.append((s_line, base_rate, secondary_rank))
            secondary_rank += 1
        else:
            ranked.append((s_line, base_rate, 1))
    return ranked


def _mppr_rate_for_rank(mppr_rule: MPPRRule, rank: int) -> Tuple[float, bool]:
    if rank == 1:
        return mppr_rule.primary_percentage, mppr_rule.primary_percentage != 1.0
    if rank == 2:
        return mppr_rule.secondary_percentage, True
    return mppr_rule.tertiary_percentage, True


@dataclass(frozen=True, slots=True)
class PolicyIndex:
    """Reusable single-pass policy lookup index compiled once per batch or claim."""
    reduce_50_codes: FrozenSet[str]
    reduce_50_citation: str
    mod25_em_codes: FrozenSet[str]
    mod25_citation: str
    mod25_carc: str
    med_nec_by_code: Dict[str, List[Tuple[PolicyRule, FrozenSet[str]]]]
    bundled_rules: Dict[str, Tuple[str, str]]
    timely_filing_by_lob: Dict[LineOfBusiness, Tuple[int, str]]


@dataclass(frozen=True, slots=True)
class ClaimPolicyContext:
    """Precomputed per-claim policy and surgical-line indexes to avoid O(L^2 * P) rescans."""
    reduce_50_codes: FrozenSet[str]
    reduce_50_citation: str
    mod25_em_codes: FrozenSet[str]
    mod25_citation: str
    mod25_carc: str
    med_nec_by_code: Dict[str, List[Tuple[PolicyRule, FrozenSet[str]]]]
    claim_diags: FrozenSet[str]
    surgical_lines_by_date: Dict[str, Set[int]]
    surgical_line_nums: FrozenSet[int]


class MPPRModifierEvaluator:
    """Evaluates clinical and procedural modifiers, multi-procedure reductions, and policy edits."""

    @staticmethod
    def compile_policies(policies: Optional[Iterable[PolicyRule]] = None) -> PolicyIndex:
        """Compiles policies into O(1) lookup tables in a single pass."""
        reduce_50_codes: Set[str] = set()
        reduce_50_citation: Optional[str] = None
        mod25_em_codes: Set[str] = set(_DEFAULT_EM_CODES)
        mod25_citation: Optional[str] = None
        mod25_carc = CARC_MISSING_INFO
        med_nec_by_code: Dict[str, List[Tuple[PolicyRule, FrozenSet[str]]]] = {}
        bundled_rules: Dict[str, Tuple[str, str]] = dict(_DEFAULT_BUNDLED_RULES)
        timely_filing_by_lob: Dict[LineOfBusiness, Tuple[int, str]] = {}

        for pol in (policies or ()):
            citation = f"{pol.policy_id}, {pol.paragraph_id}"
            if pol.rule_action == RuleAction.REDUCE_50:
                reduce_50_codes.update(pol.target_procedure_codes)
                if reduce_50_citation is None:
                    reduce_50_citation = citation
            if "25" in pol.required_modifiers:
                mod25_em_codes.update(pol.target_procedure_codes)
                if mod25_citation is None:
                    mod25_citation = citation
                    mod25_carc = pol.denial_carc or CARC_MISSING_INFO
            if pol.required_diagnosis_codes:
                req_diags = frozenset(pol.required_diagnosis_codes)
                for code in pol.target_procedure_codes:
                    med_nec_by_code.setdefault(code, []).append((pol, req_diags))
            if pol.rule_action == RuleAction.DENY and pol.denial_carc == CARC_BUNDLED:
                for code in pol.target_procedure_codes:
                    bundled_rules[code] = (pol.denial_carc, citation)
            if pol.timely_filing_limit_days is not None:
                for lob in _POLICY_TYPE_TO_LOBS.get(pol.policy_type, ()):
                    timely_filing_by_lob.setdefault(lob, (int(pol.timely_filing_limit_days), citation))

        return PolicyIndex(
            reduce_50_codes=frozenset(reduce_50_codes),
            reduce_50_citation=reduce_50_citation or _DEFAULT_MPPR_CITATION,
            mod25_em_codes=frozenset(mod25_em_codes),
            mod25_citation=mod25_citation or _DEFAULT_MOD25_CITATION,
            mod25_carc=mod25_carc,
            med_nec_by_code=med_nec_by_code,
            bundled_rules=bundled_rules,
            timely_filing_by_lob=timely_filing_by_lob,
        )

    def build_claim_context(
        self,
        claim: Claim,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _policy_index: Optional[PolicyIndex] = None,
    ) -> ClaimPolicyContext:
        """Indexes policies and same-day surgical lines once per claim."""
        pidx = _policy_index if _policy_index is not None else self.compile_policies(policies)

        surgical_lines_by_date: Dict[str, Set[int]] = {}
        surgical_nums: Set[int] = set()
        # Same-day Modifier -25 and MPPR only apply when a claim has 2+ service lines.
        if len(claim.lines) > 1:
            for line in claim.lines:
                if _is_surgical_code(line.procedure_code, pidx.reduce_50_codes):
                    surgical_lines_by_date.setdefault(line.service_date, set()).add(line.line_number)
                    surgical_nums.add(line.line_number)

        claim_diags = (
            frozenset((claim.principal_diagnosis, *claim.secondary_diagnoses))
            if pidx.med_nec_by_code
            else frozenset()
        )
        return ClaimPolicyContext(
            reduce_50_codes=pidx.reduce_50_codes,
            reduce_50_citation=pidx.reduce_50_citation,
            mod25_em_codes=pidx.mod25_em_codes,
            mod25_citation=pidx.mod25_citation,
            mod25_carc=pidx.mod25_carc,
            med_nec_by_code=pidx.med_nec_by_code,
            claim_diags=claim_diags,
            surgical_lines_by_date=surgical_lines_by_date,
            surgical_line_nums=frozenset(surgical_nums),
        )

    def _resolve_timely_filing_rule(
        self,
        claim: Claim,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _policy_index: Optional[PolicyIndex] = None,
    ) -> Tuple[int, str]:
        """Resolves timely filing day limit and citation from policies or LOB defaults."""
        if _policy_index is not None:
            resolved = _policy_index.timely_filing_by_lob.get(claim.line_of_business)
            if resolved is not None:
                return resolved
        elif policies:
            for pol in policies:
                if (
                    pol.timely_filing_limit_days is not None
                    and claim.line_of_business in _POLICY_TYPE_TO_LOBS.get(pol.policy_type, ())
                ):
                    return int(pol.timely_filing_limit_days), f"{pol.policy_id}, {pol.paragraph_id}"

        return _TIMELY_FILING_DEFAULT_LIMITS.get(claim.line_of_business, 90), _DEFAULT_TIMELY_CITATION

    def check_timely_filing(
        self,
        claim: Claim,
        contract: ContractRateCard,  # Kept in public signature for API compatibility.
        policies: Optional[List[PolicyRule]] = None,
        *,
        _policy_index: Optional[PolicyIndex] = None,
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """Checks if the claim filing date violates timely filing limits. Fails closed on bad dates."""
        limit_days, citation = self._resolve_timely_filing_rule(
            claim, policies, _policy_index=_policy_index
        )

        if not claim.lines:
            return False, "Claim contains no service lines for timely filing validation.", citation

        try:
            earliest_service = min(parse_iso_date(line.service_date) for line in claim.lines)
            dt_filing = parse_iso_date(claim.filing_date)
        except (ValueError, TypeError) as exc:
            return False, f"Invalid service or filing date: {exc}", citation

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
        *,
        _eff_window: Optional[Tuple[date, date]] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Verifies a claim line's service_date falls within the contract's active effective window."""
        try:
            svc_dt = parse_iso_date(line.service_date)
            if _eff_window is not None:
                eff_start, eff_end = _eff_window
            else:
                eff_start = parse_iso_date(contract.effective_start)
                eff_end = parse_iso_date(contract.effective_end)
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

    def evaluate_surgical_mppr(
        self,
        claim: Claim,
        contract: ContractRateCard,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _ctx: Optional[ClaimPolicyContext] = None,
    ) -> Dict[int, Dict[str, Any]]:
        """Identifies multiple surgical procedures and calculates MPPR rankings and rates."""
        if len(claim.lines) <= 1:
            return {}

        ctx = _ctx if _ctx is not None else self.build_claim_context(claim, policies)
        if len(ctx.surgical_line_nums) <= 1:
            return {}

        surgical_lines: List[Tuple[ClaimLine, float]] = []
        for line in claim.lines:
            if line.line_number in ctx.surgical_line_nums:
                base_fs = contract.fee_schedule.get(line.procedure_code, 0.0)
                if base_fs > 0:
                    surgical_lines.append((line, base_fs))

        if len(surgical_lines) <= 1:
            return {}

        mppr_rule = contract.mppr_rule
        contract_citation = contract.contract_clauses.get(
            "Section 5.1", "Section 5.1 - Multiple Procedure Reductions"
        )

        mppr_results: Dict[int, Dict[str, Any]] = {}
        for s_line, base_rate, rank in _rank_surgical_lines(surgical_lines):
            pct, is_mppr = _mppr_rate_for_rank(mppr_rule, rank)
            mppr_results[s_line.line_number] = {
                "is_mppr": is_mppr,
                "rank": rank,
                "percentage": pct,
                "allowable": round(base_rate * s_line.units * pct, 2),
                "methodology": PricingMethodology.MPPR_SURGICAL if is_mppr else PricingMethodology.FEE_SCHEDULE,
                "policy_citation": ctx.reduce_50_citation,
                "contract_citation": contract_citation,
            }
        return mppr_results

    def evaluate_modifier_25(
        self,
        claim: Claim,
        line: ClaimLine,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _ctx: Optional[ClaimPolicyContext] = None,
    ) -> Optional[Dict[str, Any]]:
        """Enforces PAYER-RP-109: same-day E&M billed with a surgical procedure requires Modifier -25."""
        if "25" in line.modifiers:
            return None

        ctx = _ctx if _ctx is not None else self.build_claim_context(claim, policies)
        if line.procedure_code not in ctx.mod25_em_codes:
            return None

        same_day_surg = ctx.surgical_lines_by_date.get(line.service_date)
        if not same_day_surg or (len(same_day_surg) == 1 and line.line_number in same_day_surg):
            return None

        return {
            "passed": False,
            "allowable": 0.00,
            "disposition": ClaimLineDisposition.DENIED,
            "carc_code": ctx.mod25_carc,
            "description": (
                f"Same-day E&M procedure {line.procedure_code} billed with surgical procedure "
                "without required Modifier -25."
            ),
            "policy_citation": ctx.mod25_citation,
        }

    def evaluate_bundling_edits(
        self,
        claim: Claim,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _policy_index: Optional[PolicyIndex] = None,
    ) -> Dict[int, Dict[str, Any]]:
        """Checks for incidental or bundled codes (e.g., CPT 99000 under PAYER-RP-018)."""
        if _policy_index is not None:
            bundled_rules = _policy_index.bundled_rules
        else:
            bundled_rules = dict(_DEFAULT_BUNDLED_RULES)
            for pol in (policies or ()):
                if pol.rule_action == RuleAction.DENY and pol.denial_carc == CARC_BUNDLED:
                    citation = f"{pol.policy_id}, {pol.paragraph_id}"
                    for code in pol.target_procedure_codes:
                        bundled_rules[code] = (pol.denial_carc, citation)

        bundling_results: Dict[int, Dict[str, Any]] = {}
        for line in claim.lines:
            hit = bundled_rules.get(line.procedure_code)
            if hit is None:
                continue
            carc, citation = hit
            bundling_results[line.line_number] = {
                "bundled": True,
                "allowable": 0.00,
                "disposition": ClaimLineDisposition.DENIED,
                "carc_code": carc,
                "description": "Bundled incidental service; payment included in primary procedure.",
                "policy_citation": citation,
            }

        return bundling_results

    def evaluate_medical_necessity(
        self,
        claim: Claim,
        line: ClaimLine,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _ctx: Optional[ClaimPolicyContext] = None,
    ) -> Optional[Dict[str, Any]]:
        """Verifies clinical indications against CMS LCD/NCD policies."""
        if _ctx is None and not policies:
            return None

        ctx = _ctx if _ctx is not None else self.build_claim_context(claim, policies)
        for pol, req_diags in ctx.med_nec_by_code.get(line.procedure_code, ()):
            if ctx.claim_diags.isdisjoint(req_diags):
                return {
                    "passed": False,
                    "allowable": 0.00,
                    "disposition": ClaimLineDisposition.DENIED,
                    "carc_code": pol.denial_carc or CARC_MISSING_INFO,
                    "description": f"Diagnosis does not meet medical necessity under {pol.policy_id}.",
                    "policy_citation": f"{pol.policy_id}, {pol.paragraph_id}",
                }
        return None

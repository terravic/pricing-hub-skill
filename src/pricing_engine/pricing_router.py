"""Pricing Router & Claim Adjudication Engine."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
import time
from typing import Any, Dict, List, Optional, Tuple
from src.config import parse_iso_date
from src.models.claim_models import Claim, ClaimLine, validate_claim_scope
from src.models.contract_models import ContractRateCard, PricingMethodology
from src.models.policy_models import PolicyRule
from src.models.pricing_models import (
    PricedClaim,
    PricedClaimLine,
    ClaimLineDisposition,
)
from src.pricing_engine.fee_schedule_calculator import FeeScheduleCalculator
from src.pricing_engine.percent_charges_calculator import PercentChargesCalculator
from src.pricing_engine.drg_facility_calculator import DRGFacilityCalculator
from src.pricing_engine.mppr_modifier_evaluator import (
    CARC_MISSING_INFO,
    CARC_TIMELY_FILING,
    ClaimPolicyContext,
    MPPRModifierEvaluator,
    PolicyIndex,
)


@dataclass(frozen=True, slots=True)
class _ClaimAdjudicationContext:
    policy_ctx: ClaimPolicyContext
    mppr_map: Dict[int, Dict[str, Any]]
    bundling_map: Dict[int, Dict[str, Any]]


def _make_priced_line(
    line: ClaimLine,
    *,
    allowable_amount: float,
    pricing_methodology: PricingMethodology,
    disposition: ClaimLineDisposition,
    denial_reason_code: Optional[str] = None,
    denial_reason_description: Optional[str] = None,
    policy_citations: Optional[List[str]] = None,
    contract_citations: Optional[List[str]] = None,
    audit_trail: Optional[List[str]] = None,
) -> PricedClaimLine:
    return PricedClaimLine(
        line_number=line.line_number,
        procedure_code=line.procedure_code,
        billed_amount=line.billed_amount,
        allowable_amount=allowable_amount,
        pricing_methodology=pricing_methodology,
        disposition=disposition,
        units=line.units,
        denial_reason_code=denial_reason_code,
        denial_reason_description=denial_reason_description,
        policy_citations=policy_citations if policy_citations is not None else [],
        contract_citations=contract_citations if contract_citations is not None else [],
        audit_trail=audit_trail if audit_trail is not None else [],
    )


def _policy_denial(line: ClaimLine, failure: Dict[str, Any], label: str) -> PricedClaimLine:
    return _make_priced_line(
        line,
        allowable_amount=0.00,
        pricing_methodology=PricingMethodology.FEE_SCHEDULE,
        disposition=ClaimLineDisposition.DENIED,
        denial_reason_code=failure["carc_code"],
        denial_reason_description=failure["description"],
        policy_citations=[failure["policy_citation"]],
        audit_trail=[f"{label} for {line.procedure_code}: {failure['description']}"],
    )


def _deny_all_lines(
    claim: Claim,
    *,
    carc_code: str,
    description: Optional[str],
    policy_citations: List[str],
    contract_citations: List[str],
    audit_entry: str,
) -> List[PricedClaimLine]:
    return [
        _make_priced_line(
            line,
            allowable_amount=0.00,
            pricing_methodology=PricingMethodology.FEE_SCHEDULE,
            disposition=ClaimLineDisposition.DENIED,
            denial_reason_code=carc_code,
            denial_reason_description=description,
            policy_citations=list(policy_citations),
            contract_citations=list(contract_citations),
            audit_trail=[audit_entry],
        )
        for line in claim.lines
    ]


def _build_priced_claim(
    claim: Claim,
    contract: ContractRateCard,
    priced_lines: List[PricedClaimLine],
    start_time: float,
) -> PricedClaim:
    all_denied = True
    any_suspended = False
    total_allowable = 0.0
    for pl in priced_lines:
        total_allowable += pl.allowable_amount
        if pl.disposition != ClaimLineDisposition.DENIED:
            all_denied = False
        if pl.disposition == ClaimLineDisposition.SUSPENDED:
            any_suspended = True

    if not priced_lines or all_denied:
        overall_disp = ClaimLineDisposition.DENIED
    elif any_suspended:
        overall_disp = ClaimLineDisposition.SUSPENDED
    else:
        overall_disp = ClaimLineDisposition.PAID

    return PricedClaim(
        claim_id=claim.claim_id,
        total_billed=claim.total_billed_amount,
        total_allowable=round(total_allowable, 2),
        overall_disposition=overall_disp,
        contract_id=contract.contract_id,
        lines=priced_lines,
        adjudication_timestamp=datetime.now(timezone.utc).isoformat(),
        execution_time_ms=round((time.perf_counter() - start_time) * 1000.0, 2),
    )


def _parse_contract_window(contract: ContractRateCard) -> Optional[Tuple[date, date]]:
    try:
        return parse_iso_date(contract.effective_start), parse_iso_date(contract.effective_end)
    except (ValueError, TypeError):
        return None


class PricingRouter:
    """Central pricing router and methodology execution engine for the Pricing Hub."""

    def __init__(self):
        self.fee_calc = FeeScheduleCalculator()
        self.poc_calc = PercentChargesCalculator()
        self.drg_calc = DRGFacilityCalculator()
        self.mod_eval = MPPRModifierEvaluator()

    def _price_drg_line(
        self,
        claim: Claim,
        line: ClaimLine,
        contract: ContractRateCard,
        drg_code: str,
        *,
        drg_priced_for_encounter: bool,
    ) -> PricedClaimLine:
        if not drg_priced_for_encounter:
            allowed, drg_details = self.drg_calc.calculate_claim_drg(claim, line, contract)
            return _make_priced_line(
                line,
                allowable_amount=allowed,
                pricing_methodology=PricingMethodology.DRG_CASE_RATE,
                disposition=ClaimLineDisposition.PAID,
                contract_citations=drg_details.get("contract_citations", []),
                audit_trail=drg_details.get("audit_trail", []),
            )

        return _make_priced_line(
            line,
            allowable_amount=0.00,
            pricing_methodology=PricingMethodology.DRG_CASE_RATE,
            disposition=ClaimLineDisposition.PAID,
            contract_citations=[self.drg_calc.section_citation(contract, drg_code)],
            audit_trail=[
                f"Included in inpatient DRG {drg_code} encounter case rate priced on primary line ($0.00 incremental)."
            ],
        )

    def _price_revenue_code_line(
        self,
        line: ClaimLine,
        contract: ContractRateCard,
    ) -> Optional[PricedClaimLine]:
        allowed, poc_details = self.poc_calc.calculate_line(line, contract)
        if allowed is not None:
            return _make_priced_line(
                line,
                allowable_amount=allowed,
                pricing_methodology=PricingMethodology.PERCENT_OF_CHARGES,
                disposition=ClaimLineDisposition.PAID,
                contract_citations=poc_details.get("contract_citations", []),
                audit_trail=[
                    f"Revenue Code {line.revenue_code} matched category '{poc_details.get('category')}'. "
                    f"Applied {poc_details.get('percent_applied') * 100}% allowable = ${allowed:,.2f}"
                ],
            )

        daily_rate = contract.per_diem_rates.get(line.revenue_code)
        if daily_rate is None:
            return None

        allowed = round(daily_rate * line.units, 2)
        citation = contract.contract_clauses.get("Section 4.2", "Per Diem Facility Rate Schedule")
        return _make_priced_line(
            line,
            allowable_amount=allowed,
            pricing_methodology=PricingMethodology.PER_DIEM,
            disposition=ClaimLineDisposition.PAID,
            contract_citations=[citation],
            audit_trail=[
                f"Revenue Code {line.revenue_code} priced via Per Diem: "
                f"${daily_rate:,.2f}/day x {line.units} units = ${allowed:,.2f}"
            ],
        )

    def _price_active_line(
        self,
        claim: Claim,
        line: ClaimLine,
        contract: ContractRateCard,
        adj_ctx: _ClaimAdjudicationContext,
        *,
        drg_priced_for_encounter: bool,
    ) -> PricedClaimLine:
        bundling_hit = adj_ctx.bundling_map.get(line.line_number)
        if bundling_hit is not None:
            return _make_priced_line(
                line,
                allowable_amount=0.00,
                pricing_methodology=PricingMethodology.BUNDLED_PACKAGE,
                disposition=ClaimLineDisposition.DENIED,
                denial_reason_code=bundling_hit["carc_code"],
                denial_reason_description=bundling_hit["description"],
                policy_citations=[bundling_hit["policy_citation"]],
                contract_citations=[contract.contract_clauses.get("Section 8.2", "Section 8.2 - Incidental Codes")],
                audit_trail=[f"Bundled procedure {line.procedure_code} denied under {bundling_hit['carc_code']}: {bundling_hit['description']}"],
            )

        mod25_failure = self.mod_eval.evaluate_modifier_25(claim, line, _ctx=adj_ctx.policy_ctx)
        if mod25_failure:
            return _policy_denial(line, mod25_failure, "Modifier -25 policy failure")

        med_nec_failure = self.mod_eval.evaluate_medical_necessity(claim, line, _ctx=adj_ctx.policy_ctx)
        if med_nec_failure:
            return _policy_denial(line, med_nec_failure, "Medical necessity failure")

        # Inpatient DRG case rate (priced once per encounter to prevent double-counting)
        drg_code = line.drg_code or (claim.metadata.get("drg_code") if isinstance(claim.metadata, dict) else None)
        if drg_code and drg_code in contract.drg_rules:
            return self._price_drg_line(
                claim, line, contract, drg_code, drg_priced_for_encounter=drg_priced_for_encounter
            )

        if line.revenue_code:
            rev_priced = self._price_revenue_code_line(line, contract)
            if rev_priced is not None:
                return rev_priced

        mppr_entry = adj_ctx.mppr_map.get(line.line_number)
        if mppr_entry and mppr_entry.get("is_mppr"):
            allowed = mppr_entry["allowable"]
            pct_label = int(round(mppr_entry["percentage"] * 100))
            return _make_priced_line(
                line,
                allowable_amount=allowed,
                pricing_methodology=PricingMethodology.MPPR_SURGICAL,
                disposition=ClaimLineDisposition.PAID,
                policy_citations=[mppr_entry["policy_citation"]],
                contract_citations=[mppr_entry["contract_citation"]],
                audit_trail=[
                    f"MPPR surgical procedure: Rank {mppr_entry['rank']} priced at {pct_label}% "
                    f"({line.units} units) = ${allowed:,.2f}"
                ],
            )

        allowed, fs_details = self.fee_calc.calculate_line(line, contract)
        if allowed is not None:
            audit = [f"CPT/HCPCS {line.procedure_code}: Base rate ${fs_details['base_rate']:,.2f} x {line.units} units = ${allowed:,.2f}"]
            if fs_details.get("split_applied"):
                audit.append(f"Diagnostic split applied: {fs_details['split_applied']}")
            policy_cits = [adj_ctx.policy_ctx.mod25_citation] if "25" in line.modifiers else []
            return _make_priced_line(
                line,
                allowable_amount=allowed,
                pricing_methodology=PricingMethodology.FEE_SCHEDULE,
                disposition=ClaimLineDisposition.PAID,
                policy_citations=policy_cits,
                contract_citations=fs_details.get("contract_citations", []),
                audit_trail=audit,
            )

        return _make_priced_line(
            line,
            allowable_amount=0.00,
            pricing_methodology=PricingMethodology.FEE_SCHEDULE,
            disposition=ClaimLineDisposition.DENIED,
            denial_reason_code=CARC_MISSING_INFO,
            denial_reason_description=fs_details.get("reason", "Procedure not contracted."),
            audit_trail=["Procedure code not found on contract rate card."],
        )

    def price_claim(
        self,
        claim: Claim,
        contract: ContractRateCard,
        policies: Optional[List[PolicyRule]] = None,
        *,
        _policy_index: Optional[PolicyIndex] = None,
    ) -> PricedClaim:
        """Adjudicates a claim against the contracted rate card and clinical policies."""
        start_time = time.perf_counter()
        if contract is None:
            raise ValueError("ContractRateCard is required to adjudicate a claim.")

        # Defense-in-depth scope gate for direct router callers
        is_in_scope, scope_reason = validate_claim_scope(claim)
        if not is_in_scope:
            rejected_lines = _deny_all_lines(
                claim,
                carc_code=CARC_MISSING_INFO,
                description=scope_reason,
                policy_citations=["Pricing Hub Scope Operating Mandate, Section 1"],
                contract_citations=[],
                audit_entry=scope_reason,
            )
            return _build_priced_claim(claim, contract, rejected_lines, start_time)

        pidx = _policy_index if _policy_index is not None else self.mod_eval.compile_policies(policies)
        is_timely, timely_msg, timely_cit = self.mod_eval.check_timely_filing(
            claim, contract, _policy_index=pidx
        )
        if not is_timely:
            timely_contract_cit = contract.contract_clauses.get("Section 7.3", "Section 7.3 - Timely Filing Limit")
            denied_lines = _deny_all_lines(
                claim,
                carc_code=CARC_TIMELY_FILING,
                description=timely_msg,
                policy_citations=[timely_cit] if timely_cit else [],
                contract_citations=[timely_contract_cit],
                audit_entry=f"Line denied for timely filing breach: {timely_msg}",
            )
            return _build_priced_claim(claim, contract, denied_lines, start_time)

        is_high_dollar = self.mod_eval.check_high_dollar_threshold(claim)
        eff_window = _parse_contract_window(contract)
        eff_contract_cit = f"Contract {contract.contract_id} Effective Window ({contract.effective_start} to {contract.effective_end})"
        adj_ctx: Optional[_ClaimAdjudicationContext] = None
        priced_lines: List[PricedClaimLine] = []
        drg_priced_for_encounter = False

        for line in claim.lines:
            # Effective-date check precedes high-dollar suspension so out-of-window >$100k lines still deny CO-16.
            is_effective, eff_msg = self.mod_eval.check_contract_effective_dates(
                line, contract, _eff_window=eff_window
            )
            if not is_effective:
                priced_lines.append(_make_priced_line(
                    line,
                    allowable_amount=0.00,
                    pricing_methodology=PricingMethodology.FEE_SCHEDULE,
                    disposition=ClaimLineDisposition.DENIED,
                    denial_reason_code=CARC_MISSING_INFO,
                    denial_reason_description=eff_msg,
                    contract_citations=[eff_contract_cit],
                    audit_trail=[eff_msg],
                ))
                continue

            if is_high_dollar:
                priced_lines.append(_make_priced_line(
                    line,
                    allowable_amount=0.00,
                    pricing_methodology=PricingMethodology.DRG_CASE_RATE if line.drg_code else PricingMethodology.FEE_SCHEDULE,
                    disposition=ClaimLineDisposition.SUSPENDED,
                    denial_reason_description="Total billed amount exceeds $100,000 threshold. Suspended for manual clinician itemized review.",
                    policy_citations=["High Dollar Clinical Review Policy (> $100,000 threshold)"],
                    contract_citations=[contract.contract_clauses.get("Section 4.2", "Section 4.2 - Inpatient Case Rates")],
                    audit_trail=[f"Total billed ${claim.total_billed_amount:,.2f} exceeds $100k threshold. Claim line suspended for review."],
                ))
                continue

            if adj_ctx is None:
                policy_ctx = self.mod_eval.build_claim_context(claim, _policy_index=pidx)
                adj_ctx = _ClaimAdjudicationContext(
                    policy_ctx=policy_ctx,
                    mppr_map=self.mod_eval.evaluate_surgical_mppr(claim, contract, _ctx=policy_ctx),
                    bundling_map=self.mod_eval.evaluate_bundling_edits(claim, _policy_index=pidx),
                )

            priced_line = self._price_active_line(
                claim, line, contract, adj_ctx, drg_priced_for_encounter=drg_priced_for_encounter
            )
            drg_priced_for_encounter = drg_priced_for_encounter or (
                priced_line.pricing_methodology == PricingMethodology.DRG_CASE_RATE
            )
            priced_lines.append(priced_line)

        return _build_priced_claim(claim, contract, priced_lines, start_time)

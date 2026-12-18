"""Pricing Engine Cog & Handshake Simulator."""

import math
from typing import Dict, Any, Optional, Tuple
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.pricing_engine.pricing_router import PricingRouter
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness
from src.models.pricing_models import ClaimLineDisposition, PricedClaim

# Synthetic defaults used when single-line inter-cog integration payloads omit optional fields.
_DEFAULT_PROC_CODE = "0001"
_DEFAULT_INPATIENT_REV_CODE = "0110"
_DEFAULT_SERVICE_DATE = "2026-01-15"
_DEFAULT_FILING_DATE = "2026-02-01"
_DEFAULT_DRG_DIAGNOSIS = "M16.11"
_DEFAULT_PROF_DIAGNOSIS = "M23.22"


def _build_single_line_claim(
    claim_id: str,
    member_context: Dict[str, Any],
    contract_context: Dict[str, Any],
    line_data: Dict[str, Any],
) -> Claim:
    lob = LineOfBusiness(member_context["line_of_business"])
    drg_code = line_data.get("drg_code") or None
    revenue_code = line_data.get("revenue_code") or (_DEFAULT_INPATIENT_REV_CODE if drg_code else None)
    raw_billed = line_data.get("billed_amount")
    billed = 0.0 if raw_billed is None else raw_billed
    service_type = str(line_data.get("service_type", "")).upper()
    claim_type = (
        ClaimType.FACILITY
        if (drg_code or revenue_code or "FACILITY" in service_type)
        else ClaimType.PROFESSIONAL
    )
    principal_diag = line_data.get("principal_diagnosis") or (
        _DEFAULT_DRG_DIAGNOSIS if drg_code else _DEFAULT_PROF_DIAGNOSIS
    )

    raw_units = line_data.get("units")
    line = ClaimLine(
        line_number=1,
        procedure_code=line_data.get("procedure_code") or _DEFAULT_PROC_CODE,
        billed_amount=billed,
        units=1.0 if raw_units is None else raw_units,
        drg_code=drg_code,
        revenue_code=revenue_code,
        modifiers=list(line_data.get("modifiers") or []),
        service_date=line_data.get("service_date") or _DEFAULT_SERVICE_DATE,
    )
    return Claim(
        claim_id=claim_id,
        claim_type=claim_type,
        line_of_business=lob,
        member_id=member_context["member_id"],
        billing_provider_npi=contract_context["provider_npi"],
        rendering_provider_npi=contract_context["provider_npi"],
        principal_diagnosis=principal_diag,
        lines=[line],
        total_billed_amount=line.billed_amount,
        filing_date=line_data.get("filing_date") or _DEFAULT_FILING_DATE,
    )


def _finite_non_negative(value: Any, field_name: str) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise ValueError(f"Benefit field '{field_name}' must be numeric, got bool {value!r}.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Benefit field '{field_name}' must be numeric, got {value!r}.") from exc
    if not math.isfinite(num):
        raise ValueError(f"Benefit field '{field_name}' must be finite, got {value!r}.")
    return max(0.0, num)


def _calculate_cost_share(
    priced: PricedClaim,
    benefit_context: Optional[Dict[str, Any]],
) -> Tuple[float, float]:
    """Splits a paid allowable into (member_responsibility, plan_paid_amount)."""
    if priced.overall_disposition != ClaimLineDisposition.PAID or priced.total_allowable <= 0:
        return 0.0, 0.0
    if benefit_context is None:
        return 0.0, round(priced.total_allowable, 2)

    ded_rem = _finite_non_negative(benefit_context.get("deductible_remaining"), "deductible_remaining")
    coins_pct = min(1.0, _finite_non_negative(benefit_context.get("coinsurance_percentage"), "coinsurance_percentage"))
    ded_applied = min(priced.total_allowable, ded_rem)
    coins_applied = max(0.0, priced.total_allowable - ded_applied) * coins_pct
    member_resp = round(min(priced.total_allowable, ded_applied + coins_applied), 2)
    oop_rem = benefit_context.get("oop_remaining")
    if oop_rem is not None:
        member_resp = round(min(member_resp, _finite_non_negative(oop_rem, "oop_remaining")), 2)
    plan_paid = round(max(0.0, priced.total_allowable - member_resp), 2)
    return member_resp, plan_paid


class PricingEngineCog:
    """Inter-cog pricing execution component that receives inputs from Member, Benefit, and Contract Cogs."""

    def __init__(self, contract_parser: ContractParser, policy_parser: PolicyParser):
        self.contract_parser = contract_parser
        self.policy_parser = policy_parser
        self.router = PricingRouter()

    def execute_pricing(
        self,
        claim_id: str,
        member_context: Dict[str, Any],
        benefit_context: Optional[Dict[str, Any]],
        contract_context: Dict[str, Any],
        line_data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Runs the pricing engine given inter-cog upstream inputs."""
        contract = self.contract_parser.get_contract_by_id(contract_context["resolved_contract_id"])
        if not contract:
            raise ValueError(f"Contract {contract_context['resolved_contract_id']} not found.")

        claim = _build_single_line_claim(claim_id, member_context, contract_context, line_data)
        policies = list(self.policy_parser.policies.values())
        priced = self.router.price_claim(claim, contract, policies)

        benefit_dict = benefit_context if isinstance(benefit_context, dict) else None
        member_resp, plan_paid = _calculate_cost_share(priced, benefit_dict)
        first_line = priced.lines[0]
        return {
            "claim_id": claim_id,
            "calculated_allowable": priced.total_allowable,
            "overall_disposition": priced.overall_disposition.value,
            "pricing_methodology": first_line.pricing_methodology.value,
            "denial_reason_code": first_line.denial_reason_code,
            "benefit_tier": benefit_dict.get("in_network_tier") if benefit_dict is not None else None,
            "member_responsibility": member_resp,
            "plan_paid_amount": plan_paid,
            "contract_citations": first_line.contract_citations,
            "policy_citations": first_line.policy_citations,
            "audit_trail": first_line.audit_trail,
        }

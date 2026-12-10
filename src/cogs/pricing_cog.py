"""Pricing Engine Cog & Handshake Simulator."""

from typing import Dict, Any, Optional
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.pricing_engine.pricing_router import PricingRouter
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness
from src.models.pricing_models import ClaimLineDisposition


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

        lob = LineOfBusiness(member_context["line_of_business"])
        proc_code = line_data.get("procedure_code") or "0001"
        drg_code = line_data.get("drg_code") or None
        revenue_code = line_data.get("revenue_code") or ("0110" if drg_code else None)
        billed = float(line_data.get("billed_amount", 0.0))
        units = float(line_data.get("units", 1.0))
        modifiers = list(line_data.get("modifiers") or [])
        service_date = line_data.get("service_date") or "2026-01-15"
        filing_date = line_data.get("filing_date") or "2026-02-01"
        service_type = str(line_data.get("service_type", "")).upper()

        claim_type = (
            ClaimType.FACILITY
            if (drg_code or revenue_code or "FACILITY" in service_type)
            else ClaimType.PROFESSIONAL
        )
        principal_diag = line_data.get("principal_diagnosis") or ("M16.11" if drg_code else "M23.22")

        line = ClaimLine(
            line_number=1,
            procedure_code=proc_code,
            billed_amount=billed,
            units=units,
            drg_code=drg_code,
            revenue_code=revenue_code,
            modifiers=modifiers,
            service_date=service_date,
        )

        claim = Claim(
            claim_id=claim_id,
            claim_type=claim_type,
            line_of_business=lob,
            member_id=member_context["member_id"],
            billing_provider_npi=contract_context["provider_npi"],
            rendering_provider_npi=contract_context["provider_npi"],
            principal_diagnosis=principal_diag,
            lines=[line],
            total_billed_amount=billed,
            filing_date=filing_date,
        )

        policies = list(self.policy_parser.policies.values())
        priced = self.router.price_claim(claim, contract, policies)

        # Apply member benefit cost-sharing context to adjudicated allowable
        member_resp = 0.0
        plan_paid = 0.0
        benefit_tier = benefit_context.get("in_network_tier") if isinstance(benefit_context, dict) else None
        if priced.overall_disposition == ClaimLineDisposition.PAID and priced.total_allowable > 0:
            if isinstance(benefit_context, dict):
                ded_rem = max(0.0, float(benefit_context.get("deductible_remaining", 0.0)))
                coins_pct = max(0.0, float(benefit_context.get("coinsurance_percentage", 0.0)))
                oop_rem = benefit_context.get("oop_remaining")

                ded_applied = min(priced.total_allowable, ded_rem)
                coins_applied = max(0.0, priced.total_allowable - ded_applied) * coins_pct
                raw_resp = round(ded_applied + coins_applied, 2)
                if oop_rem is not None:
                    member_resp = round(min(raw_resp, max(0.0, float(oop_rem))), 2)
                else:
                    member_resp = raw_resp
            plan_paid = round(max(0.0, priced.total_allowable - member_resp), 2)

        first_line = priced.lines[0] if priced.lines else None
        return {
            "claim_id": claim_id,
            "calculated_allowable": priced.total_allowable,
            "overall_disposition": priced.overall_disposition.value,
            "pricing_methodology": first_line.pricing_methodology.value if first_line else None,
            "denial_reason_code": first_line.denial_reason_code if first_line else None,
            "benefit_tier": benefit_tier,
            "member_responsibility": member_resp,
            "plan_paid_amount": plan_paid,
            "contract_citations": first_line.contract_citations if first_line else [],
            "policy_citations": first_line.policy_citations if first_line else [],
            "audit_trail": first_line.audit_trail if first_line else [],
        }

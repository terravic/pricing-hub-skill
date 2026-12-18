"""Contract Pick Cog Simulator."""

from typing import Dict, Any, Optional
from src.ingestion.contract_parser import ContractParser
from src.models.claim_models import LineOfBusiness
from src.models.contract_models import ContractRateCard, PricingMethodology


def _select_methodology(
    contract: ContractRateCard,
    service_type: Optional[str],
    drg_code: Optional[str],
    revenue_code: Optional[str],
) -> PricingMethodology:
    svc_upper = (service_type or "").upper()
    if drg_code and drg_code in contract.drg_rules:
        return PricingMethodology.DRG_CASE_RATE
    if contract.find_percent_of_charges_rule(revenue_code):
        return PricingMethodology.PERCENT_OF_CHARGES
    if revenue_code and revenue_code in contract.per_diem_rates:
        return PricingMethodology.PER_DIEM
    if "INPATIENT" in svc_upper and contract.drg_rules:
        return PricingMethodology.DRG_CASE_RATE
    if contract.fee_schedule:
        return PricingMethodology.FEE_SCHEDULE
    if contract.drg_rules:
        return PricingMethodology.DRG_CASE_RATE
    return PricingMethodology.PERCENT_OF_CHARGES


class ContractPickCog:
    """Matches billing/rendering provider NPI to active contracted rate schedules."""

    def __init__(self, contract_parser: ContractParser):
        self.contract_parser = contract_parser

    def resolve_contract(
        self,
        provider_npi: str,
        lob_str: str,
        service_type: Optional[str] = None,
        drg_code: Optional[str] = None,
        revenue_code: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            lob = LineOfBusiness(lob_str)
        except ValueError:
            return None

        contract = self.contract_parser.get_contract_for_provider(provider_npi, lob=lob)
        if not contract:
            return None

        primary_methodology = _select_methodology(contract, service_type, drg_code, revenue_code)

        return {
            "provider_npi": provider_npi,
            "resolved_contract_id": contract.contract_id,
            "contract_name": contract.contract_name,
            "effective_start": contract.effective_start,
            "effective_end": contract.effective_end,
            "pricing_methodology": primary_methodology.value,
        }

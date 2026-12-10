"""Contract Pick Cog Simulator."""

from typing import Dict, Any, Optional
from src.ingestion.contract_parser import ContractParser
from src.models.claim_models import LineOfBusiness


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

        svc_upper = (service_type or "").upper()
        if drg_code or "INPATIENT" in svc_upper:
            primary_methodology = "DRG_CASE_RATE"
        elif revenue_code and any(
            r.revenue_code_prefix and revenue_code.startswith(r.revenue_code_prefix)
            for r in contract.percent_of_charges_rules
        ):
            primary_methodology = "PERCENT_OF_CHARGES"
        elif revenue_code and revenue_code in contract.per_diem_rates:
            primary_methodology = "PER_DIEM"
        elif contract.fee_schedule:
            primary_methodology = "FEE_SCHEDULE"
        elif contract.drg_rules:
            primary_methodology = "DRG_CASE_RATE"
        else:
            primary_methodology = "PERCENT_OF_CHARGES"

        return {
            "provider_npi": provider_npi,
            "resolved_contract_id": contract.contract_id,
            "contract_name": contract.contract_name,
            "effective_start": contract.effective_start,
            "effective_end": contract.effective_end,
            "pricing_methodology": primary_methodology,
        }

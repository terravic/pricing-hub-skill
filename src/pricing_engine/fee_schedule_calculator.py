"""Fee Schedule / RBRVS Rate Calculator."""

from typing import Dict, Any, Optional, Tuple
from src.models.claim_models import ClaimLine
from src.models.contract_models import ContractRateCard, PricingMethodology


class FeeScheduleCalculator:
    """Calculates allowable amounts based on contracted physician and outpatient fee schedules."""

    def calculate_line(
        self,
        line: ClaimLine,
        contract: ContractRateCard,
    ) -> Tuple[Optional[float], Dict[str, Any]]:
        """Calculates allowable for a single claim line against the contract fee schedule.
        Returns (allowable_amount, calculation_metadata).
        """
        proc_code = line.procedure_code
        modifiers = line.modifiers
        fee_schedule = contract.fee_schedule

        target_key = proc_code
        split_applied: Optional[str] = None
        base_rate: Optional[float] = None

        if modifiers:
            if "26" in modifiers:
                key_26 = f"{proc_code}-26"
                rate_26 = fee_schedule.get(key_26)
                if rate_26 is not None:
                    target_key = key_26
                    base_rate = rate_26
                    split_applied = "26 - Professional Component"
            elif "TC" in modifiers:
                key_tc = f"{proc_code}-TC"
                rate_tc = fee_schedule.get(key_tc)
                if rate_tc is not None:
                    target_key = key_tc
                    base_rate = rate_tc
                    split_applied = "TC - Technical Component"

        if base_rate is None:
            base_rate = fee_schedule.get(proc_code)
            if base_rate is None:
                return None, {"reason": f"Procedure {proc_code} not found in fee schedule"}

        allowable = round(base_rate * line.units, 2)
        citation = (
            contract.contract_clauses.get("Section 6.4", "Section 6.4 - Diagnostic Splitting")
            if split_applied
            else contract.contract_clauses.get("Section 3.1", "Section 3.1 - Standard Physician Fee Schedule")
        )
        return allowable, {
            "matched_key": target_key,
            "base_rate": base_rate,
            "units": line.units,
            "allowable": allowable,
            "split_applied": split_applied,
            "contract_citations": [citation],
            "methodology": PricingMethodology.FEE_SCHEDULE,
        }

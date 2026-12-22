"""Fee Schedule / RBRVS Rate Calculator."""

from typing import Dict, Any, List, Optional, Tuple
from src.models.claim_models import ClaimLine
from src.models.contract_models import ContractRateCard, PricingMethodology

_COMPONENT_SPLITS: Tuple[Tuple[str, str], ...] = (
    ("26", "26 - Professional Component"),
    ("TC", "TC - Technical Component"),
)


def _resolve_fee_entry(
    proc_code: str,
    modifiers: List[str],
    fee_schedule: Dict[str, float],
) -> Optional[Tuple[str, float, Optional[str]]]:
    for mod, split_label in _COMPONENT_SPLITS:
        if mod in modifiers:
            comp_key = f"{proc_code}-{mod}"
            comp_rate = fee_schedule.get(comp_key)
            if comp_rate is not None:
                return comp_key, comp_rate, split_label
            break

    base_rate = fee_schedule.get(proc_code)
    if base_rate is None:
        return None
    return proc_code, base_rate, None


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
        resolved = _resolve_fee_entry(line.procedure_code, line.modifiers, contract.fee_schedule)
        if resolved is None:
            return None, {"reason": f"Procedure {line.procedure_code} not found in fee schedule"}

        target_key, base_rate, split_applied = resolved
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

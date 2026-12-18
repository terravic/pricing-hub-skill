"""Benefit Accumulator Cog Simulator."""

from typing import Dict, Any, Optional
from src.cogs._store import load_member_benefits

_TIER_IN_NETWORK = "TIER_1"
_TIER_OUT_OF_NETWORK = "OUT_OF_NETWORK"


class BenefitAccumulatorCog:
    """Calculates member benefit cost-sharing, deductibles remaining, and network tier."""

    def __init__(self, benefits_file: Optional[str] = None):
        self.members: Dict[str, Any] = load_member_benefits(benefits_file)

    def evaluate_benefits(self, member_id: str, is_in_network: bool = True) -> Optional[Dict[str, Any]]:
        record = self.members.get(member_id)
        if not isinstance(record, dict):
            return None

        indiv_ded = float(record.get("individual_deductible") or 0.0)
        ded_met = float(record.get("deductible_met") or 0.0)
        oop_max = float(record.get("out_of_pocket_max") or 0.0)
        oop_acc = float(record.get("oop_accumulated") or 0.0)
        deductible_rem = max(0.0, indiv_ded - ded_met)
        oop_rem = max(0.0, oop_max - oop_acc)
        tier = _TIER_IN_NETWORK if is_in_network else _TIER_OUT_OF_NETWORK

        return {
            "member_id": member_id,
            "in_network_tier": tier,
            "deductible_remaining": round(deductible_rem, 2),
            "copay_pcp": float(record.get("copay_pcp") or 0.0),
            "copay_specialist": float(record.get("copay_specialist") or 0.0),
            "coinsurance_percentage": float(record.get("coinsurance_percentage") or 0.0),
            "oop_remaining": round(oop_rem, 2),
        }

"""Inpatient DRG Case Rate and Outlier Calculator."""

from typing import Dict, Any, Optional, Tuple
from src.models.claim_models import Claim, ClaimLine
from src.models.contract_models import ContractRateCard, PricingMethodology


class DRGFacilityCalculator:
    """Calculates inpatient facility allowable using CMS MS-DRG case rate methodologies and outliers."""

    @staticmethod
    def section_citation(contract: ContractRateCard, drg_code: str) -> str:
        return contract.contract_clauses.get(
            "Section 4.2",
            f"Section 4.2 - Inpatient Facility DRG Adjudication (DRG {drg_code})",
        )

    def calculate_claim_drg(
        self,
        claim: Claim,
        line: ClaimLine,
        contract: ContractRateCard,
    ) -> Tuple[Optional[float], Dict[str, Any]]:
        """Calculates allowable for an inpatient DRG claim line."""
        drg_code = line.drg_code or claim.metadata.get("drg_code")
        rule = contract.drg_rules.get(drg_code) if drg_code else None
        if rule is None:
            return None, {"reason": f"DRG code '{drg_code}' not defined in contract rules."}

        drg_payment = rule.calculate_allowable(claim.total_billed_amount)
        citation = self.section_citation(contract, drg_code)

        audit = [
            f"Matched Inpatient DRG {drg_code}: {rule.description}",
            f"Base Rate: ${rule.base_rate:,.2f} x Weight: {rule.relative_weight} = ${drg_payment['base_payment']:,.2f}",
        ]
        if drg_payment["is_outlier"]:
            marginal_pct = f"{rule.outlier_marginal_rate * 100:g}%"
            audit.append(
                f"Outlier Threshold Exceeded: Billed ${claim.total_billed_amount:,.2f} > ${rule.outlier_threshold:,.2f}. "
                f"Marginal {marginal_pct} add-on: ${drg_payment['outlier_payment']:,.2f}"
            )
        audit.append(f"Total DRG Allowable: ${drg_payment['total_allowable']:,.2f}")

        return drg_payment["total_allowable"], {
            "drg_code": drg_code,
            "base_payment": drg_payment["base_payment"],
            "outlier_payment": drg_payment["outlier_payment"],
            "is_outlier": drg_payment["is_outlier"],
            "allowable": drg_payment["total_allowable"],
            "contract_citations": [citation],
            "methodology": PricingMethodology.DRG_CASE_RATE,
            "audit_trail": audit,
        }

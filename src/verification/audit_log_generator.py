"""Chain-of-Thought Audit Log Generator with Policy Paragraph Citations."""

from typing import Dict, Any
from src.models.claim_models import Claim
from src.models.pricing_models import PricedClaim


class AuditLogGenerator:
    """Generates human-readable and machine-verifiable Chain-of-Thought audit logs."""

    def generate_claim_audit_trail(self, claim: Claim, priced: PricedClaim) -> Dict[str, Any]:
        """Assembles a comprehensive audit record for an adjudicated claim."""
        lines_audit = [
            {
                "line_number": pl.line_number,
                "procedure_code": pl.procedure_code,
                "billed_charge": f"${pl.billed_amount:,.2f}",
                "allowable_amount": f"${pl.allowable_amount:,.2f}",
                "pricing_methodology": pl.pricing_methodology.value,
                "disposition": pl.disposition.value,
                "denial_carc": pl.denial_reason_code,
                "denial_description": pl.denial_reason_description,
                "contract_citations": pl.contract_citations,
                "policy_citations": pl.policy_citations,
                "calculation_reasoning": pl.audit_trail,
            }
            for pl in priced.lines
        ]

        return {
            "claim_id": claim.claim_id,
            "line_of_business": claim.line_of_business.value,
            "claim_type": claim.claim_type.value,
            "member_id": claim.member_id,
            "billing_provider_npi": claim.billing_provider_npi,
            "contract_id": priced.contract_id,
            "principal_diagnosis": claim.principal_diagnosis,
            "adjudication_timestamp": priced.adjudication_timestamp,
            "summary": {
                "total_billed": f"${priced.total_billed:,.2f}",
                "total_allowable": f"${priced.total_allowable:,.2f}",
                "contractual_adjustment": f"${priced.total_billed - priced.total_allowable:,.2f}",
                "overall_disposition": priced.overall_disposition.value,
                "execution_time_ms": f"{priced.execution_time_ms} ms",
            },
            "line_item_audit": lines_audit,
        }

    def format_markdown_report(self, audit_doc: Dict[str, Any]) -> str:
        """Formats an audit document into clean Markdown for presentation or logging."""
        md = [
            f"### Claim Adjudication Audit Report: `{audit_doc['claim_id']}`",
            f"- **Line of Business**: {audit_doc['line_of_business']} | **Type**: {audit_doc['claim_type']}",
            f"- **Member ID**: `{audit_doc['member_id']}` | **Contract ID**: `{audit_doc['contract_id']}`",
            f"- **Financial Summary**: Billed: **{audit_doc['summary']['total_billed']}** | Allowable: **{audit_doc['summary']['total_allowable']}** | Disposition: **`{audit_doc['summary']['overall_disposition']}`**\n",
            "| Line | CPT/Rev | Billed | Allowable | Method | Disp | Policy / Contract Citations |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]

        for line in audit_doc["line_item_audit"]:
            cits = "; ".join(line["policy_citations"] + line["contract_citations"]) or "N/A"
            md.append(
                f"| {line['line_number']} | {line['procedure_code']} | {line['billed_charge']} | "
                f"{line['allowable_amount']} | {line['pricing_methodology']} | {line['disposition']} | {cits} |"
            )

        md.append("\n**Chain of Thought Adjudication Steps:**")
        for line in audit_doc["line_item_audit"]:
            md.append(f"- **Line {line['line_number']} ({line['procedure_code']})**: " + " | ".join(line["calculation_reasoning"]))

        return "\n".join(md)

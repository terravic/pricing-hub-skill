#!/usr/bin/env python3
"""CLI utility to ingest contracts, rate cards, and clinical reimbursement policies."""

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.config import resolve_data_path
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.ui.dashboard_generator import generate_dashboard, print_dashboard_banner


def main():
    parser = argparse.ArgumentParser(description="Ingest contracts and clinical policies into Pricing Hub.")
    parser.add_argument(
        "--contracts-dir",
        default=resolve_data_path("contracts"),
        help="Path to contracts directory",
    )
    parser.add_argument(
        "--policies-dir",
        default=resolve_data_path("policies"),
        help="Path to policies directory",
    )
    parser.add_argument(
        "--dashboard-output",
        default=None,
        help="Optional output path for generated dashboard HTML (defaults to output/dashboard.html)",
    )
    args = parser.parse_args()

    print("=================================================================")
    print("        PRICING HUB: CONTRACT & POLICY INGESTION ENGINE          ")
    print("=================================================================\n")

    # 1. Ingest Contracts
    print(f"[*] Ingesting Provider Contracts from: {args.contracts_dir}")
    contract_parser = ContractParser()
    contract_results = contract_parser.load_directory(args.contracts_dir)
    print(f"    - Contracts Loaded: {contract_results['loaded']}")
    print(f"    - Contracts Failed: {contract_results['failed']}")

    for contract_id in contract_results["contracts"]:
        contract = contract_parser.contracts[contract_id]
        print(f"\n    >> Contract ID: {contract.contract_id} ({contract.contract_name})")
        print(f"       Line of Business: {contract.line_of_business.value}")
        print(f"       Effective Window: {contract.effective_start} to {contract.effective_end}")
        print(f"       Fee Schedule Rates: {len(contract.fee_schedule)} codes")
        print(f"       DRG Case Rates: {len(contract.drg_rules)} codes")
        print(f"       % of Charges Rules: {len(contract.percent_of_charges_rules)} rules")
        print(f"       Provider NPIs: {', '.join(contract.provider_npi_list)}")

    if contract_results["errors"]:
        print(f"\n[!] Contract Ingestion Errors: {contract_results['errors']}")

    print(f"\n[*] Ingesting Clinical Reimbursement Policies from: {args.policies_dir}")
    policy_parser = PolicyParser()
    policy_results = policy_parser.load_directory(args.policies_dir)
    print(f"    - Policy Rules Loaded: {policy_results['loaded_rules']}")
    print(f"    - Policy Files Failed: {policy_results['failed_files']}")

    for policy in policy_parser.policies.values():
        print(f"\n    >> Policy ID: {policy.policy_id} - {policy.policy_title}")
        print(f"       Type: {policy.policy_type.value} | Paragraph: {policy.paragraph_id}")
        print(f"       Target Codes: {', '.join(policy.target_procedure_codes) if policy.target_procedure_codes else 'GLOBAL'}")
        print(f"       Action: {policy.rule_action.value} | CARC: {policy.denial_carc or 'N/A'}")
        print(f"       Citation: {policy.citation_text}")

    if policy_results["errors"]:
        print(f"\n[!] Policy Ingestion Errors: {policy_results['errors']}")

    has_errors = bool(
        contract_results["errors"]
        or policy_results["errors"]
        or contract_results["failed"] > 0
        or policy_results["failed_files"] > 0
    )

    if has_errors:
        print("\n=================================================================")
        print("INGESTION STATUS: FAILED. Resolve errors before adjudication.")
        print("=================================================================")
        sys.exit(1)

    print("\n=================================================================")
    print("INGESTION STATUS: SUCCESSFUL. Ready for Claim Adjudication.")
    print("=================================================================")

    out_path = generate_dashboard(results=contract_results, task_type="ingestion", output_path=args.dashboard_output)
    print_dashboard_banner(task_name="Contract and Policy Ingestion", output_path=out_path)


if __name__ == "__main__":
    main()

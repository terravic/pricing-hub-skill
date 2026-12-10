#!/usr/bin/env python3
"""CLI utility to execute automated allowable amount verification and generate Chain-of-Thought audit trails."""

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.config import resolve_data_path
from src.verification.validation_runner import ValidationRunner
from src.verification.audit_log_generator import AuditLogGenerator


def main():
    parser = argparse.ArgumentParser(description="Run Automated Allowable Amount Verification on claims.")
    parser.add_argument(
        "--claims-file",
        default=resolve_data_path("golden_dataset", "golden_claims_all.json"),
        help="Path to claims dataset",
    )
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
        "--sample-audit",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Print sample Chain of Thought audit report (use --no-sample-audit to disable)",
    )
    parser.add_argument(
        "--dashboard-output",
        default=None,
        help="Optional output path for generated dashboard HTML (defaults to output/dashboard.html)",
    )
    args = parser.parse_args()

    print("=================================================================")
    print("      PRICING HUB: AUTOMATED ALLOWABLE AMOUNT VERIFICATION       ")
    print("=================================================================\n")
    print(f"[*] Loading test claims from: {args.claims_file}")

    runner = ValidationRunner(
        contracts_dir=args.contracts_dir,
        policies_dir=args.policies_dir,
    )

    if runner.contract_load_results["errors"]:
        print(f"[!] Contract load errors: {runner.contract_load_results['errors']}")
        sys.exit(1)
    if runner.policy_load_results["errors"]:
        print(f"[!] Policy load errors: {runner.policy_load_results['errors']}")
        sys.exit(1)

    try:
        results = runner.run_validation(args.claims_file)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[!] Verification error: {exc}")
        sys.exit(1)

    print("\n-----------------------------------------------------------------")
    print("                  BATCH VERIFICATION RESULTS                     ")
    print("-----------------------------------------------------------------")
    print(f"Total Claims Evaluated : {results['total_claims']}")
    print(f"Ground-Truth Checked   : {results['ground_truth_checked_claims']}")
    print(f"Claims Passed (Parity) : {results['passed_claims']}")
    print(f"Claims Failed          : {results['failed_claims']}")
    concordance_disp = f"{results['concordance_rate']}%" if results["concordance_rate"] is not None else "N/A (no ground truth)"
    print(f"Concordance Accuracy   : {concordance_disp}")
    print(f"Total Billed Charges   : ${results['total_billed']:,.2f}")
    print(f"Total Allowable Amount : ${results['total_allowable']:,.2f}")
    print(f"Contractual Discount   : ${results['total_billed'] - results['total_allowable']:,.2f}")
    print(f"Execution Duration     : {results['elapsed_seconds']} seconds")
    if results["elapsed_seconds"] > 0:
        throughput = round(results["total_claims"] / results["elapsed_seconds"], 1)
        print(f"Processing Throughput  : {throughput} claims/second")

    has_failures = bool(results["discrepancies"] or results["failed_claims"] > 0 or results["load_errors"])
    if has_failures:
        print(f"\n[!] Discrepancies / Failures Detected: {len(results['discrepancies'])} discrepancy(ies), {results['failed_claims']} failed claim(s)")
        for idx, d in enumerate(results["discrepancies"], 1):
            print(f"    {idx}. Claim {d['claim_id']} Line {d['line_number']} [{d['discrepancy_type']}]: {d['root_cause']}")
        for err in results["load_errors"]:
            print(f"    [Load Error] {err}")
    elif results["ground_truth_checked_claims"] == 0:
        print(
            f"\n[i] ADJUDICATED WITHOUT GROUND TRUTH: {results['unverified_claims']} claim(s) priced; "
            "no ground-truth expectations present in input file."
        )
    else:
        print("\n[+] SUCCESS: ZERO DISCREPANCIES DETECTED. 100% GROUND TRUTH PARITY ACHIEVED.")

    # Print a sample Chain-of-Thought audit report
    if args.sample_audit:
        print("\n=================================================================")
        print("          SAMPLE AUDIT TRAIL (CHAIN OF THOUGHT CITATION)         ")
        print("=================================================================\n")
        loaded_claims, _, _ = runner.claim_loader.load_claims_file(args.claims_file)
        if loaded_claims:
            claim = loaded_claims[5] if len(loaded_claims) > 5 else loaded_claims[0]
            contract = runner.contract_parser.get_contract_for_provider(
                claim.billing_provider_npi,
                lob=claim.line_of_business,
            )
            if contract is not None:
                policies = list(runner.policy_parser.policies.values())
                priced = runner.router.price_claim(claim, contract, policies)

                audit_gen = AuditLogGenerator()
                doc = audit_gen.generate_claim_audit_trail(claim, priced)
                print(audit_gen.format_markdown_report(doc))
            else:
                print(
                    f"[!] Sample audit skipped: no contracted rate card found for NPI "
                    f"'{claim.billing_provider_npi}' under LOB '{claim.line_of_business.value}'."
                )

    print("\n=================================================================")
    print("VERIFICATION COMPLETED.")
    print("=================================================================")

    from src.ui.dashboard_generator import generate_dashboard, print_dashboard_banner
    generate_dashboard(
        results=results,
        task_type="verification",
        claims_file=args.claims_file,
        output_path=args.dashboard_output,
    )
    print_dashboard_banner(task_name="Allowable Amount Verification", claims_file=args.claims_file)

    if has_failures:
        sys.exit(1)


if __name__ == "__main__":
    main()

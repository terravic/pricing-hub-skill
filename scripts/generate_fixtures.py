"""Script to generate synthetic test data package and the 100-Claim Golden Dataset.
Produces:
1. data/contracts/ (Commercial, Medicare Advantage, Medicaid MCO)
2. data/policies/ (CMS LCD/NCD, Commercial Payer Reimbursement Policies)
3. data/benefits/ (Member SBC & Accumulator Profiles)
4. data/mapping_matrix/ (Rule-to-Policy cross-reference matrix in CSV and JSON)
5. data/claim_line_dispositions/ (Dispositions: Paid, Denied, Suspended)
6. data/integration_tests/ (Cog interaction test cases)
7. data/golden_dataset/ (100 Golden Claims with exact ground truth)
"""

from collections import Counter
import csv
import json
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"

_DRG_CATALOG = (
    ("470", "Major Hip and Knee Joint Replacement w/o MCC", 1.95),
    ("871", "Septicemia or Severe Sepsis w/o MV >96 Hours w/ MCC", 1.72),
    ("194", "Simple Pneumonia & Pleurisy w/ CC", 0.98),
)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def _build_drg_rules(
    base_rate: float,
    outlier_threshold: float,
    outlier_marginal_rate: float,
) -> dict[str, dict[str, Any]]:
    return {
        code: {
            "drg_code": code,
            "description": description,
            "base_rate": base_rate,
            "relative_weight": relative_weight,
            "outlier_threshold": outlier_threshold,
            "outlier_marginal_rate": outlier_marginal_rate,
        }
        for code, description, relative_weight in _DRG_CATALOG
    }


def _line_expectation(
    line_number: int,
    expected_allowable: float,
    *,
    expected_disposition: str = "PAID",
    pricing_methodology: str = "FEE_SCHEDULE",
    denial_carc: str | None = None,
) -> dict[str, Any]:
    return {
        "line_number": line_number,
        "expected_allowable": expected_allowable,
        "expected_disposition": expected_disposition,
        "pricing_methodology": pricing_methodology,
        "denial_carc": denial_carc,
    }


def _build_golden_claim(
    *,
    claim_id: str,
    claim_type: str,
    line_of_business: str,
    member_id: str,
    provider_npi: str,
    principal_diagnosis: str,
    total_billed_amount: float,
    lines: list[dict[str, Any]],
    expected_total_allowable: float,
    expected_policy_citations: list[str],
    line_expectations: list[dict[str, Any]],
    secondary_diagnoses: list[str] | None = None,
    filing_date: str = "2026-02-01",
    expected_disposition: str = "PAID",
    facility_type_code: str | None = None,
    admission_date: str | None = None,
    discharge_date: str | None = None,
) -> dict[str, Any]:
    claim: dict[str, Any] = {
        "claim_id": claim_id,
        "claim_type": claim_type,
        "line_of_business": line_of_business,
        "member_id": member_id,
        "billing_provider_npi": provider_npi,
        "rendering_provider_npi": provider_npi,
    }
    if facility_type_code is not None:
        claim["facility_type_code"] = facility_type_code
    claim["principal_diagnosis"] = principal_diagnosis
    claim["secondary_diagnoses"] = list(secondary_diagnoses) if secondary_diagnoses else []
    if admission_date is not None:
        claim["admission_date"] = admission_date
    if discharge_date is not None:
        claim["discharge_date"] = discharge_date
    copied_lines = [
        {**line, "modifiers": list(line["modifiers"])} if "modifiers" in line else dict(line)
        for line in lines
    ]
    claim.update({
        "filing_date": filing_date,
        "total_billed_amount": total_billed_amount,
        "lines": copied_lines,
        "expected_total_allowable": expected_total_allowable,
        "expected_disposition": expected_disposition,
        "expected_policy_citations": list(expected_policy_citations),
        "line_expectations": [dict(exp) for exp in line_expectations],
    })
    return claim


def _build_golden_cohort(
    id_prefix: str,
    start: int,
    end_inclusive: int,
    **claim_kwargs: Any,
) -> list[dict[str, Any]]:
    return [
        _build_golden_claim(claim_id=f"{id_prefix}-{i:03d}", **claim_kwargs)
        for i in range(start, end_inclusive + 1)
    ]


def create_contracts():
    contracts_dir = DATA_DIR / "contracts"

    # 1. Commercial Contract
    commercial_contract = {
        "contract_id": "CTR-COMM-2026",
        "contract_name": "Regional Commercial Health Network Agreement",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["1982730192", "1548291034", "1827391029", "1293840192", "1992830111"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {
            "99203": 150.00,
            "99204": 210.00,
            "99213": 120.00,
            "99214": 165.00,
            "99215": 225.00,
            "29881": 1250.00,  # Arthroscopy knee meniscectomy
            "29882": 1400.00,  # Arthroscopy knee meniscus repair
            "45378": 850.00,   # Diagnostic Colonoscopy
            "45380": 950.00,   # Colonoscopy with biopsy
            "71046": 85.00,    # Chest X-ray 2 views
            "71046-26": 35.00, # Professional component
            "71046-TC": 50.00, # Technical component
            "93000": 60.00,    # Electrocardiogram complete
            "93000-26": 25.00, # ECG Professional component
            "93000-TC": 35.00, # ECG Technical component
            "99000": 0.00,     # Specimen handling (Bundled)
            "36415": 15.00,    # Routine venipuncture
        },
        "drg_rules": _build_drg_rules(10500.00, 45000.00, 0.80),
        "percent_of_charges_rules": [
            {
                "category": "Unlisted Surgical / Medical Supplies",
                "revenue_code_prefix": "0270",
                "percent_allowable": 0.60,
            },
            {
                "category": "Operating Room Services",
                "revenue_code_prefix": "0360",
                "percent_allowable": 0.65,
            },
        ],
        "per_diem_rates": {
            "0110": 1800.00,  # Room & Board - General
            "0200": 3500.00,  # Intensive Care Unit (ICU)
        },
        "contract_clauses": {
            "Section 3.1": "Professional Fee Schedule: Rates established in Exhibit A govern standard allowable payments.",
            "Section 4.2": "Inpatient Facility DRG Adjudication: Base rate multiplied by CMS Relative Weight. High cost outliers qualify if total billed exceeds $45,000 threshold, paid at 80% marginal factor.",
            "Section 5.1": "Multiple Procedure Payment Reduction (MPPR): Primary surgical procedure reimbursed at 100% of fee schedule; secondary and subsequent qualifying surgical procedures reimbursed at 50%.",
            "Section 6.4": "Diagnostic Splitting: When billed with modifier 26 or TC, allowable splits strictly to professional/technical schedules.",
            "Section 7.3": "Timely Filing Limit: All claims must be submitted within 90 days of the date of service. Untimely claims are non-reimbursable.",
            "Section 8.2": "Incidental and Bundled Codes: CPT 99000 (handling) is considered bundled into primary service and is non-payable.",
        },
    }

    # 2. Medicare Advantage Contract
    medicare_contract = {
        "contract_id": "CTR-MED-ADV-2026",
        "contract_name": "National Medicare Advantage Provider Contract",
        "line_of_business": "MEDICARE",
        "provider_npi_list": ["1649201948", "1748291034", "1982730192"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {
            "99203": 115.00,
            "99204": 168.00,
            "99213": 95.00,
            "99214": 135.00,
            "99215": 185.00,
            "29881": 950.00,
            "29882": 1050.00,
            "45378": 650.00,
            "45380": 730.00,
            "71046": 65.00,
            "71046-26": 28.00,
            "71046-TC": 37.00,
            "93000": 45.00,
            "93000-26": 18.00,
            "93000-TC": 27.00,
            "99000": 0.00,
            "36415": 10.00,
        },
        "drg_rules": _build_drg_rules(7200.00, 40000.00, 0.80),
        "percent_of_charges_rules": [
            {
                "category": "Unlisted Hospital Charges",
                "revenue_code_prefix": "0270",
                "percent_allowable": 0.50,
            }
        ],
        "per_diem_rates": {
            "0110": 1350.00,
            "0200": 2600.00,
        },
        "contract_clauses": {
            "Section 2.1": "CMS Fee Schedule Parity: Physician allowable is pegged directly to the CMS MPFS Medicare Advantage rate file.",
            "Section 3.5": "CMS IPPS DRG Methodology: Inpatient stays reimbursed under CMS Inpatient Prospective Payment System base rates.",
            "Section 4.1": "CMS MPPR Regulations: Multiple surgical reductions follow CMS Chapter 13 MPFS rules (50% reduction on secondary).",
            "Section 6.1": "Timely Filing: Medicare Advantage timely filing limit is 365 calendar days from service date.",
        },
    }

    # 3. Medicaid Contract
    medicaid_contract = {
        "contract_id": "CTR-MCD-MCO-2026",
        "contract_name": "Community Medicaid Managed Care Agreement",
        "line_of_business": "MEDICAID",
        "provider_npi_list": ["1382910492", "1982730192", "1182739401"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {
            "99203": 90.00,
            "99204": 130.00,
            "99213": 75.00,
            "99214": 105.00,
            "99215": 145.00,
            "29881": 780.00,
            "29882": 880.00,
            "45378": 520.00,
            "45380": 590.00,
            "71046": 50.00,
            "71046-26": 20.00,
            "71046-TC": 30.00,
            "93000": 35.00,
            "93000-26": 15.00,
            "93000-TC": 20.00,
            "99000": 0.00,
            "36415": 8.00,
        },
        "drg_rules": _build_drg_rules(6100.00, 35000.00, 0.75),
        "percent_of_charges_rules": [
            {
                "category": "Medicaid Supplies",
                "revenue_code_prefix": "0270",
                "percent_allowable": 0.45,
            }
        ],
        "per_diem_rates": {
            "0110": 1100.00,
            "0200": 2100.00,
        },
        "contract_clauses": {
            "Section 1.4": "State Medicaid Fee Base: Reimbursed in accordance with the State Department of Health Fee Schedule.",
            "Section 2.3": "Prior Authorization Required: Select surgical procedures require documented state prior authorization.",
            "Section 3.2": "Timely Filing: Medicaid claims must be filed within 180 calendar days of service.",
        },
    }

    _write_json(contracts_dir / "commercial_provider_contract.json", commercial_contract)
    _write_json(contracts_dir / "medicare_advantage_contract.json", medicare_contract)
    _write_json(contracts_dir / "medicaid_managed_care_contract.json", medicaid_contract)
    print("Contracts generated.")


def create_policies():
    policies_dir = DATA_DIR / "policies"

    cms_policies = [
        {
            "policy_id": "CMS-NCD-220.4",
            "policy_title": "Diagnostic Ultrasound in Cardiac Procedures",
            "policy_type": "CMS_NCD",
            "paragraph_id": "Paragraph 3.1(a)",
            "target_procedure_codes": ["93000", "93000-26", "93000-TC"],
            "rule_action": "ALLOW",
            "required_diagnosis_codes": ["I25.10", "I50.9", "R07.9", "I10"],
            "bundled_exclusive_codes": [],
            "required_modifiers": [],
            "citation_text": "CMS National Coverage Determination (NCD) 220.4, Paragraph 3.1(a): Diagnostic cardiac evaluation is covered when primary indication includes atherosclerotic heart disease (I25.10), heart failure (I50.9), or chest pain (R07.9).",
            "rule_description": "Medical necessity verification for diagnostic electrocardiograms and cardiac ultrasound.",
            "denial_carc": "CO-16",
        },
        {
            "policy_id": "CMS-LCD-L33587",
            "policy_title": "Spinal Injections and Pain Interventions",
            "policy_type": "CMS_LCD",
            "paragraph_id": "Paragraph 4.2(b)",
            "target_procedure_codes": ["64490", "64493"],
            "rule_action": "ALLOW",
            "required_diagnosis_codes": ["M54.5", "M47.816"],
            "bundled_exclusive_codes": [],
            "required_modifiers": [],
            "citation_text": "CMS Local Coverage Determination (LCD) L33587, Paragraph 4.2(b): Interventional spine injections require documented failed conservative therapy and qualifying lumbar radiculopathy diagnosis.",
            "rule_description": "Facet injection medical necessity and prior authorization guidelines.",
            "denial_carc": "CO-16",
        },
    ]

    commercial_policies = [
        {
            "policy_id": "PAYER-RP-042",
            "policy_title": "Multiple Procedure Payment Reduction (MPPR) for Surgery",
            "policy_type": "COMMERCIAL_REIMBURSEMENT",
            "paragraph_id": "Paragraph 4.1",
            "target_procedure_codes": ["29882", "29881"],
            "rule_action": "REDUCE_50",
            "required_diagnosis_codes": [],
            "bundled_exclusive_codes": [],
            "required_modifiers": ["51", "59"],
            "citation_text": "Commercial Reimbursement Policy RP-042, Paragraph 4.1: When multiple surgical procedures are performed during the same operative session, the highest-valued procedure is reimbursed at 100% and secondary procedures are reduced by 50%.",
            "rule_description": "Applies 50% discount to lower-ranked surgical claim lines when performed in conjunction with primary arthroscopy.",
            "denial_carc": None,
        },
        {
            "policy_id": "PAYER-RP-109",
            "policy_title": "Same-Day Evaluation & Management with Procedure (Modifier -25)",
            "policy_type": "COMMERCIAL_REIMBURSEMENT",
            "paragraph_id": "Paragraph 3.2",
            "target_procedure_codes": ["99213", "99214", "99215"],
            "rule_action": "ALLOW",
            "required_diagnosis_codes": [],
            "bundled_exclusive_codes": [],
            "required_modifiers": ["25"],
            "citation_text": "Commercial Reimbursement Policy RP-109, Paragraph 3.2: E&M codes billed on the same day as a minor surgical procedure are payable only when appended with Modifier -25 indicating a significant, separately identifiable service.",
            "rule_description": "Modifier -25 verification for same-day office visit with procedure.",
            "denial_carc": "CO-16",
        },
        {
            "policy_id": "PAYER-RP-018",
            "policy_title": "Incidental and Bundled Services Policy",
            "policy_type": "COMMERCIAL_REIMBURSEMENT",
            "paragraph_id": "Paragraph 5.1",
            "target_procedure_codes": ["99000"],
            "rule_action": "DENY",
            "required_diagnosis_codes": [],
            "bundled_exclusive_codes": ["36415", "99213", "99214"],
            "required_modifiers": [],
            "citation_text": "Commercial Reimbursement Policy RP-018, Paragraph 5.1: CPT 99000 (specimen handling) is an integral component of venipuncture and office encounters. It is bundled and non-reimbursable.",
            "rule_description": "Automated denial of bundled specimen handling fees under CARC CO-97.",
            "denial_carc": "CO-97",
        },
        {
            "policy_id": "PAYER-RP-003",
            "policy_title": "Timely Filing Limit Adjudication Policy",
            "policy_type": "COMMERCIAL_REIMBURSEMENT",
            "paragraph_id": "Paragraph 1.2",
            "target_procedure_codes": [],
            "rule_action": "DENY",
            "required_diagnosis_codes": [],
            "bundled_exclusive_codes": [],
            "required_modifiers": [],
            "timely_filing_limit_days": 90,
            "citation_text": "Commercial Reimbursement Policy RP-003, Paragraph 1.2: Claims submitted past the 90-day contractual timely filing window are denied with CARC CO-29.",
            "rule_description": "Enforces 90-day submission deadline from the date of service.",
            "denial_carc": "CO-29",
        },
    ]

    _write_json(policies_dir / "cms_lcd_ncd_policies.json", cms_policies)
    _write_json(policies_dir / "commercial_reimbursement_policies.json", commercial_policies)
    print("Policies generated.")


def create_benefits():
    benefits_dir = DATA_DIR / "benefits"

    member_benefits = {
        "MEM-COMM-001": {
            "member_id": "MEM-COMM-001",
            "line_of_business": "COMMERCIAL",
            "plan_name": "Premier Silver PPO 2000",
            "individual_deductible": 2000.00,
            "deductible_met": 1500.00,
            "copay_pcp": 25.00,
            "copay_specialist": 50.00,
            "coinsurance_percentage": 0.20,
            "out_of_pocket_max": 7500.00,
            "oop_accumulated": 2100.00,
            "active": True,
        },
        "MEM-MED-042": {
            "member_id": "MEM-MED-042",
            "line_of_business": "MEDICARE",
            "plan_name": "National Medicare Choice Plus",
            "individual_deductible": 0.00,
            "deductible_met": 0.00,
            "copay_pcp": 0.00,
            "copay_specialist": 35.00,
            "coinsurance_percentage": 0.00,
            "out_of_pocket_max": 3400.00,
            "oop_accumulated": 450.00,
            "active": True,
        },
        "MEM-MCD-089": {
            "member_id": "MEM-MCD-089",
            "line_of_business": "MEDICAID",
            "plan_name": "Community State Health Plan",
            "individual_deductible": 0.00,
            "deductible_met": 0.00,
            "copay_pcp": 0.00,
            "copay_specialist": 0.00,
            "coinsurance_percentage": 0.00,
            "out_of_pocket_max": 0.00,
            "oop_accumulated": 0.00,
            "active": True,
        },
    }

    _write_json(benefits_dir / "member_benefits_accumulators.json", member_benefits)
    print("Benefits generated.")


def create_mapping_matrix():
    matrix_dir = DATA_DIR / "mapping_matrix"
    matrix_dir.mkdir(parents=True, exist_ok=True)

    rows = [
        {
            "rule_id": "RULE-FS-001",
            "rule_name": "Standard Fee Schedule Allowable",
            "line_item_edit": "Allowable pegged to contracted physician fee schedule",
            "contract_section": "Section 3.1 - Standard Fee Schedule",
            "policy_document": "PAYER-RP-001 / CMS MPFS",
            "policy_paragraph": "Paragraph 1.1",
            "adjudication_action": "ALLOW",
            "carc_code": "CO-45",
            "description": "Calculates contractual discount between billed charge and fee schedule allowable."
        },
        {
            "rule_id": "RULE-MPPR-002",
            "rule_name": "Multiple Procedure Payment Reduction (MPPR)",
            "line_item_edit": "Secondary surgical procedure allowable reduced by 50%",
            "contract_section": "Section 5.1 - Multiple Procedure Reductions",
            "policy_document": "PAYER-RP-042",
            "policy_paragraph": "Paragraph 4.1",
            "adjudication_action": "REDUCE_50",
            "carc_code": "CO-59",
            "description": "Reduces second and subsequent surgical procedures performed on same date."
        },
        {
            "rule_id": "RULE-SPLIT-003",
            "rule_name": "Diagnostic Split Modifier 26/TC",
            "line_item_edit": "Splits global diagnostic code into Professional (-26) or Technical (-TC)",
            "contract_section": "Section 6.4 - Diagnostic Splitting",
            "policy_document": "PAYER-RP-055",
            "policy_paragraph": "Paragraph 2.4",
            "adjudication_action": "ALLOW_SPLIT",
            "carc_code": "CO-45",
            "description": "Applies dedicated component fee schedule when modifier 26 or TC is present."
        },
        {
            "rule_id": "RULE-MOD25-004",
            "rule_name": "Modifier -25 Same Day E&M with Procedure",
            "line_item_edit": "Requires Modifier -25 when E&M billed on same date as minor surgery",
            "contract_section": "Section 3.1 & Exhibit C",
            "policy_document": "PAYER-RP-109",
            "policy_paragraph": "Paragraph 3.2",
            "adjudication_action": "ALLOW_OR_DENY",
            "carc_code": "CO-16",
            "description": "Denies E&M without modifier -25 when concurrent surgical code exists."
        },
        {
            "rule_id": "RULE-BUNDLE-005",
            "rule_name": "Incidental Specimen Handling Bundling",
            "line_item_edit": "CPT 99000 bundled into primary lab / office visit",
            "contract_section": "Section 8.2 - Incidental Codes",
            "policy_document": "PAYER-RP-018",
            "policy_paragraph": "Paragraph 5.1",
            "adjudication_action": "DENY",
            "carc_code": "CO-97",
            "description": "Denies handling charge as bundled into primary venipuncture or office code."
        },
        {
            "rule_id": "RULE-DRG-006",
            "rule_name": "Inpatient DRG Case Rate Adjudication",
            "line_item_edit": "Priced via Base Rate x Relative Weight + High-Cost Outlier",
            "contract_section": "Section 4.2 - Inpatient Case Rates",
            "policy_document": "CMS IPPS Final Rule",
            "policy_paragraph": "Section IV.B",
            "adjudication_action": "ALLOW_DRG",
            "carc_code": "CO-45",
            "description": "Calculates prospective DRG payment and checks $45,000 threshold for 80% marginal outlier."
        },
        {
            "rule_id": "RULE-TIMELY-007",
            "rule_name": "Contractual Timely Filing Enforcement",
            "line_item_edit": "Claim filing date > 90 days after service date",
            "contract_section": "Section 7.3 - Timely Filing Limit",
            "policy_document": "PAYER-RP-003",
            "policy_paragraph": "Paragraph 1.2",
            "adjudication_action": "DENY",
            "carc_code": "CO-29",
            "description": "Denies entire claim or line item when submission exceeds contractual filing window."
        },
        {
            "rule_id": "RULE-MED-NEC-008",
            "rule_name": "Medical Necessity LCD/NCD Verification",
            "line_item_edit": "Diagnosis code must match approved CMS LCD indication",
            "contract_section": "Section 2.1 - Clinical Policy Guidelines",
            "policy_document": "CMS-NCD-220.4",
            "policy_paragraph": "Paragraph 3.1(a)",
            "adjudication_action": "ALLOW_OR_DENY",
            "carc_code": "CO-16",
            "description": "Denies diagnostic imaging or specialty procedures when diagnosis fails LCD/NCD criteria."
        },
    ]

    csv_path = matrix_dir / "rule_to_policy_matrix.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    _write_json(matrix_dir / "rule_to_policy_matrix.json", rows)
    print("Mapping matrix generated.")


def create_claim_dispositions():
    disp_dir = DATA_DIR / "claim_line_dispositions"

    dispositions = [
        {
            "case_id": "DISP-CASE-001",
            "category": "PAID",
            "description": "Clean office visit (99214) with valid diagnosis and active contract rate",
            "claim_type": "PROFESSIONAL",
            "expected_disposition": "PAID",
            "expected_carc": "CO-45",
            "notes": "Payment matches fee schedule ($165.00), contractual discount applied.",
        },
        {
            "case_id": "DISP-CASE-002",
            "category": "DENIED",
            "description": "Specimen handling fee (99000) billed alongside venipuncture (36415)",
            "claim_type": "PROFESSIONAL",
            "expected_disposition": "DENIED",
            "expected_carc": "CO-97",
            "notes": "Bundled service; no separate allowable.",
        },
        {
            "case_id": "DISP-CASE-003",
            "category": "DENIED",
            "description": "Claim submitted 120 days post-service exceeding 90-day timely filing limit",
            "claim_type": "PROFESSIONAL",
            "expected_disposition": "DENIED",
            "expected_carc": "CO-29",
            "notes": "Denial for untimely filing.",
        },
        {
            "case_id": "DISP-CASE-004",
            "category": "DENIED",
            "description": "Cardiac diagnostic (93000) billed with non-qualifying diagnosis (Z00.00)",
            "claim_type": "PROFESSIONAL",
            "expected_disposition": "DENIED",
            "expected_carc": "CO-16",
            "notes": "Medical necessity requirement not met under CMS-NCD-220.4.",
        },
        {
            "case_id": "DISP-CASE-005",
            "category": "SUSPENDED",
            "description": "Inpatient high-dollar complex facility claim exceeding $100,000 threshold",
            "claim_type": "FACILITY",
            "expected_disposition": "SUSPENDED",
            "expected_carc": None,
            "notes": "Suspended for manual clinician itemized bill audit.",
        },
    ]

    _write_json(disp_dir / "disposition_test_cases.json", dispositions)
    print("Claim line dispositions generated.")


def create_integration_tests():
    integ_dir = DATA_DIR / "integration_tests"

    cog_fixtures = [
        {
            "test_id": "COG-TEST-001",
            "description": "End-to-End Cog Handshake: Commercial Member with Knee Arthroscopy",
            "member_pick_cog": {
                "input_member_id": "MEM-COMM-001",
                "expected_lob": "COMMERCIAL",
                "expected_plan": "Premier Silver PPO 2000",
                "eligibility_status": "ACTIVE",
            },
            "benefit_cog": {
                "deductible_remaining": 500.00,
                "coinsurance_rate": 0.20,
                "in_network_tier": "TIER_1",
            },
            "contract_cog": {
                "billing_npi": "1982730192",
                "resolved_contract_id": "CTR-COMM-2026",
                "pricing_methodology": "FEE_SCHEDULE",
            },
            "pricing_cog": {
                "procedure_code": "29881",
                "billed_amount": 3500.00,
                "expected_allowable": 1250.00,
            },
            "verification_cog": {
                "expected_allowable": 1250.00,
                "expected_disposition": "PAID",
                "rule_citation": "Section 3.1 / Exhibit A",
            },
        },
        {
            "test_id": "COG-TEST-002",
            "description": "End-to-End Cog Handshake: Medicare Advantage Inpatient Admission",
            "member_pick_cog": {
                "input_member_id": "MEM-MED-042",
                "expected_lob": "MEDICARE",
                "expected_plan": "National Medicare Choice Plus",
                "eligibility_status": "ACTIVE",
            },
            "benefit_cog": {
                "deductible_remaining": 0.00,
                "copay_amount": 0.00,
                "in_network_tier": "TIER_1",
            },
            "contract_cog": {
                "billing_npi": "1649201948",
                "resolved_contract_id": "CTR-MED-ADV-2026",
                "pricing_methodology": "DRG_CASE_RATE",
            },
            "pricing_cog": {
                "drg_code": "470",
                "billed_amount": 25000.00,
                "expected_allowable": 14040.00,  # 7200 * 1.95
            },
            "verification_cog": {
                "expected_allowable": 14040.00,
                "expected_disposition": "PAID",
                "rule_citation": "Section 3.5 / CMS IPPS",
            },
        },
    ]

    _write_json(integ_dir / "cog_integration_matrix.json", cog_fixtures)
    print("Integration test fixtures generated.")


def create_golden_dataset():
    golden_dir = DATA_DIR / "golden_dataset"

    # 100 Curated Golden Claims:
    # 1-25: Commercial Professional
    # 26-45: Commercial Facility
    # 46-65: Medicare Advantage Professional
    # 66-80: Medicare Advantage Facility
    # 81-90: Medicaid Managed Care Professional
    # 91-100: Medicaid Managed Care Facility
    claims: list[dict[str, Any]] = []

    # --- Commercial Professional (1 to 25) ---
    # Case 1-5: Clean Office visits
    claims.extend(_build_golden_cohort(
        "CLM-COMM-PROF", 1, 5,
        claim_type="PROFESSIONAL", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1982730192",
        principal_diagnosis="I10", secondary_diagnoses=["E11.9"],
        total_billed_amount=250.00,
        lines=[{"line_number": 1, "procedure_code": "99214", "billed_amount": 250.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"}],
        expected_total_allowable=165.00,
        expected_policy_citations=["Section 3.1 - Standard Fee Schedule"],
        line_expectations=[_line_expectation(1, 165.00)],
    ))

    # Case 6-10: Office visit + Surgical procedure with MPPR and Modifier -25
    # 99214 mod 25 ($165) + 29881 ($1250 @ 100%) + 29882 ($1400 @ 50% = $700) = $2,115.00
    claims.extend(_build_golden_cohort(
        "CLM-COMM-PROF", 6, 10,
        claim_type="PROFESSIONAL", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1982730192",
        principal_diagnosis="M23.22",
        total_billed_amount=6500.00,
        lines=[
            {"line_number": 1, "procedure_code": "99214", "billed_amount": 350.00, "units": 1.0, "modifiers": ["25"], "service_date": "2026-01-15"},
            {"line_number": 2, "procedure_code": "29881", "billed_amount": 3200.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"},
            {"line_number": 3, "procedure_code": "29882", "billed_amount": 2950.00, "units": 1.0, "modifiers": ["51"], "service_date": "2026-01-15"},
        ],
        expected_total_allowable=2115.00,
        expected_policy_citations=[
            "PAYER-RP-109, Paragraph 3.2",
            "PAYER-RP-042, Paragraph 4.1",
            "Section 5.1 - Multiple Procedure Reductions",
        ],
        line_expectations=[
            _line_expectation(1, 165.00),
            _line_expectation(2, 1250.00),
            _line_expectation(3, 700.00, pricing_methodology="MPPR_SURGICAL"),
        ],
    ))

    # Case 11-15: Diagnostic Split (Chest X-ray 71046 with mod 26 -> $35.00)
    claims.extend(_build_golden_cohort(
        "CLM-COMM-PROF", 11, 15,
        claim_type="PROFESSIONAL", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1982730192",
        principal_diagnosis="R05.9",
        total_billed_amount=180.00,
        lines=[{"line_number": 1, "procedure_code": "71046", "billed_amount": 180.00, "units": 1.0, "modifiers": ["26"], "service_date": "2026-01-15"}],
        expected_total_allowable=35.00,
        expected_policy_citations=["Section 6.4 - Diagnostic Splitting"],
        line_expectations=[_line_expectation(1, 35.00)],
    ))

    # Case 16-20: Bundled Specimen Handling Denied (99000 CO-97) + Venipuncture paid ($15.00)
    claims.extend(_build_golden_cohort(
        "CLM-COMM-PROF", 16, 20,
        claim_type="PROFESSIONAL", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1982730192",
        principal_diagnosis="E11.9",
        total_billed_amount=55.00,
        lines=[
            {"line_number": 1, "procedure_code": "36415", "billed_amount": 25.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"},
            {"line_number": 2, "procedure_code": "99000", "billed_amount": 30.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"},
        ],
        expected_total_allowable=15.00,
        expected_policy_citations=["PAYER-RP-018, Paragraph 5.1"],
        line_expectations=[
            _line_expectation(1, 15.00),
            _line_expectation(2, 0.00, expected_disposition="DENIED", pricing_methodology="BUNDLED_PACKAGE", denial_carc="CO-97"),
        ],
    ))

    # Case 21-25: Timely Filing Denied (137 days after Jan 15 -> exceeds 90 days)
    claims.extend(_build_golden_cohort(
        "CLM-COMM-PROF", 21, 25,
        claim_type="PROFESSIONAL", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1982730192",
        principal_diagnosis="I10", filing_date="2026-06-01",
        total_billed_amount=250.00,
        lines=[{"line_number": 1, "procedure_code": "99214", "billed_amount": 250.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"}],
        expected_total_allowable=0.00,
        expected_disposition="DENIED",
        expected_policy_citations=["PAYER-RP-003, Paragraph 1.2"],
        line_expectations=[_line_expectation(1, 0.00, expected_disposition="DENIED", denial_carc="CO-29")],
    ))

    # --- Commercial Facility (26 to 45) ---
    # Case 26-35: Inpatient DRG 470 base allowable $20,475.00 (10500 * 1.95)
    claims.extend(_build_golden_cohort(
        "CLM-COMM-FAC", 26, 35,
        claim_type="FACILITY", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1548291034",
        facility_type_code="111", principal_diagnosis="M16.11", secondary_diagnoses=["I10"],
        admission_date="2026-01-10", discharge_date="2026-01-14",
        total_billed_amount=35000.00,
        lines=[{"line_number": 1, "procedure_code": "0001", "revenue_code": "0110", "billed_amount": 35000.00, "units": 4.0, "drg_code": "470", "service_date": "2026-01-10"}],
        expected_total_allowable=20475.00,
        expected_policy_citations=["Section 4.2 - Inpatient Case Rates"],
        line_expectations=[_line_expectation(1, 20475.00, pricing_methodology="DRG_CASE_RATE")],
    ))

    # Case 36-40: Inpatient DRG 470 High-Cost Outlier ($20,475 + ($55,000 - $45,000) * 0.80 = $28,475.00)
    claims.extend(_build_golden_cohort(
        "CLM-COMM-FAC", 36, 40,
        claim_type="FACILITY", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1548291034",
        facility_type_code="111", principal_diagnosis="M16.11", secondary_diagnoses=["I10", "E11.9"],
        admission_date="2026-01-10", discharge_date="2026-01-16",
        total_billed_amount=55000.00,
        lines=[{"line_number": 1, "procedure_code": "0001", "revenue_code": "0110", "billed_amount": 55000.00, "units": 6.0, "drg_code": "470", "service_date": "2026-01-10"}],
        expected_total_allowable=28475.00,
        expected_policy_citations=["Section 4.2 - Inpatient Case Rates & Outlier Threshold"],
        line_expectations=[_line_expectation(1, 28475.00, pricing_methodology="DRG_CASE_RATE")],
    ))

    # Case 41-45: Outpatient Facility Surgery Percent of Charges (Rev Code 0360 @ 65%: $8,000 -> $5,200.00)
    claims.extend(_build_golden_cohort(
        "CLM-COMM-FAC", 41, 45,
        claim_type="FACILITY", line_of_business="COMMERCIAL",
        member_id="MEM-COMM-001", provider_npi="1548291034",
        facility_type_code="131", principal_diagnosis="K29.00",
        total_billed_amount=8000.00,
        lines=[{"line_number": 1, "procedure_code": "45378", "revenue_code": "0360", "billed_amount": 8000.00, "units": 1.0, "service_date": "2026-01-15"}],
        expected_total_allowable=5200.00,
        expected_policy_citations=["Section 3.2 - Percent of Billed Charges"],
        line_expectations=[_line_expectation(1, 5200.00, pricing_methodology="PERCENT_OF_CHARGES")],
    ))

    # --- Medicare Advantage Professional (46 to 65) ---
    # Case 46-55: Medicare Clean Office Visits (99214 @ $135.00)
    claims.extend(_build_golden_cohort(
        "CLM-MED-PROF", 46, 55,
        claim_type="PROFESSIONAL", line_of_business="MEDICARE",
        member_id="MEM-MED-042", provider_npi="1649201948",
        principal_diagnosis="I10", secondary_diagnoses=["I25.10"],
        total_billed_amount=220.00,
        lines=[{"line_number": 1, "procedure_code": "99214", "billed_amount": 220.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"}],
        expected_total_allowable=135.00,
        expected_policy_citations=["Section 2.1 - CMS Fee Schedule Parity"],
        line_expectations=[_line_expectation(1, 135.00)],
    ))

    # Case 56-60: Medicare Diagnostic ECG with Medical Necessity indication (93000 @ $45.00)
    claims.extend(_build_golden_cohort(
        "CLM-MED-PROF", 56, 60,
        claim_type="PROFESSIONAL", line_of_business="MEDICARE",
        member_id="MEM-MED-042", provider_npi="1649201948",
        principal_diagnosis="I25.10",
        total_billed_amount=90.00,
        lines=[{"line_number": 1, "procedure_code": "93000", "billed_amount": 90.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"}],
        expected_total_allowable=45.00,
        expected_policy_citations=["CMS-NCD-220.4, Paragraph 3.1(a)"],
        line_expectations=[_line_expectation(1, 45.00)],
    ))

    # Case 61-65: Medicare Diagnostic ECG without qualifying diagnosis -> Medical necessity denial (CO-16)
    claims.extend(_build_golden_cohort(
        "CLM-MED-PROF", 61, 65,
        claim_type="PROFESSIONAL", line_of_business="MEDICARE",
        member_id="MEM-MED-042", provider_npi="1649201948",
        principal_diagnosis="M54.5",
        total_billed_amount=90.00,
        lines=[{"line_number": 1, "procedure_code": "93000", "billed_amount": 90.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"}],
        expected_total_allowable=0.00,
        expected_disposition="DENIED",
        expected_policy_citations=["CMS-NCD-220.4, Paragraph 3.1(a)"],
        line_expectations=[_line_expectation(1, 0.00, expected_disposition="DENIED", denial_carc="CO-16")],
    ))

    # --- Medicare Advantage Facility (66 to 80) ---
    # Case 66-75: Inpatient DRG 470 Medicare Base: 7200 * 1.95 = $14,040.00
    claims.extend(_build_golden_cohort(
        "CLM-MED-FAC", 66, 75,
        claim_type="FACILITY", line_of_business="MEDICARE",
        member_id="MEM-MED-042", provider_npi="1649201948",
        facility_type_code="111", principal_diagnosis="M16.11", secondary_diagnoses=["I10"],
        admission_date="2026-01-12", discharge_date="2026-01-15",
        total_billed_amount=28000.00,
        lines=[{"line_number": 1, "procedure_code": "0001", "revenue_code": "0110", "billed_amount": 28000.00, "units": 3.0, "drg_code": "470", "service_date": "2026-01-12"}],
        expected_total_allowable=14040.00,
        expected_policy_citations=["Section 3.5 - CMS IPPS DRG Methodology"],
        line_expectations=[_line_expectation(1, 14040.00, pricing_methodology="DRG_CASE_RATE")],
    ))

    # Case 76-80: Inpatient High-Dollar Suspended Claim (> $100,000 threshold for manual audit)
    claims.extend(_build_golden_cohort(
        "CLM-MED-FAC", 76, 80,
        claim_type="FACILITY", line_of_business="MEDICARE",
        member_id="MEM-MED-042", provider_npi="1649201948",
        facility_type_code="111", principal_diagnosis="I21.09", secondary_diagnoses=["I50.9", "N17.9"],
        admission_date="2026-01-02", discharge_date="2026-01-20",
        total_billed_amount=115000.00,
        lines=[{"line_number": 1, "procedure_code": "0001", "revenue_code": "0200", "billed_amount": 115000.00, "units": 18.0, "drg_code": "871", "service_date": "2026-01-02"}],
        expected_total_allowable=0.00,
        expected_disposition="SUSPENDED",
        expected_policy_citations=["High Dollar Clinical Review Policy (> $100,000 threshold)"],
        line_expectations=[_line_expectation(1, 0.00, expected_disposition="SUSPENDED", pricing_methodology="DRG_CASE_RATE")],
    ))

    # --- Medicaid Managed Care Professional (81 to 90) ---
    # Case 81-90: Medicaid Office Visits (99214 @ $105.00)
    claims.extend(_build_golden_cohort(
        "CLM-MCD-PROF", 81, 90,
        claim_type="PROFESSIONAL", line_of_business="MEDICAID",
        member_id="MEM-MCD-089", provider_npi="1382910492",
        principal_diagnosis="J45.909",
        total_billed_amount=160.00,
        lines=[{"line_number": 1, "procedure_code": "99214", "billed_amount": 160.00, "units": 1.0, "modifiers": [], "service_date": "2026-01-15"}],
        expected_total_allowable=105.00,
        expected_policy_citations=["Section 1.4 - State Medicaid Fee Base"],
        line_expectations=[_line_expectation(1, 105.00)],
    ))

    # --- Medicaid Managed Care Facility (91 to 100) ---
    # Case 91-100: Inpatient DRG 470 Medicaid Base: 6100 * 1.95 = $11,895.00
    claims.extend(_build_golden_cohort(
        "CLM-MCD-FAC", 91, 100,
        claim_type="FACILITY", line_of_business="MEDICAID",
        member_id="MEM-MCD-089", provider_npi="1382910492",
        facility_type_code="111", principal_diagnosis="M16.11",
        admission_date="2026-01-10", discharge_date="2026-01-13",
        total_billed_amount=22000.00,
        lines=[{"line_number": 1, "procedure_code": "0001", "revenue_code": "0110", "billed_amount": 22000.00, "units": 3.0, "drg_code": "470", "service_date": "2026-01-10"}],
        expected_total_allowable=11895.00,
        expected_policy_citations=["Section 1.4 - State Medicaid Fee Base & DRG Rates"],
        line_expectations=[_line_expectation(1, 11895.00, pricing_methodology="DRG_CASE_RATE")],
    ))

    breakdown_counts = Counter(
        f"{c['line_of_business'].lower()}_{c['claim_type'].lower()}" for c in claims
    )
    disp_counts = Counter(c["expected_disposition"] for c in claims)
    manifest = {
        "dataset_name": "Pricing Hub 100-Claim Golden Dataset",
        "version": "1.0.0",
        "total_claims": len(claims),
        "breakdown": {
            key: breakdown_counts[key]
            for key in (
                "commercial_professional",
                "commercial_facility",
                "medicare_professional",
                "medicare_facility",
                "medicaid_professional",
                "medicaid_facility",
            )
        },
        "supported_methodologies": [
            "FEE_SCHEDULE",
            "PERCENT_OF_CHARGES",
            "DRG_CASE_RATE",
            "MPPR_SURGICAL",
            "BUNDLED_PACKAGE",
        ],
        "disposition_counts": {
            disp: disp_counts[disp] for disp in ("PAID", "DENIED", "SUSPENDED")
        },
    }

    _write_json(golden_dir / "golden_dataset_manifest.json", manifest)

    prof_claims = [c for c in claims if c["claim_type"] == "PROFESSIONAL"]
    fac_claims = [c for c in claims if c["claim_type"] == "FACILITY"]

    _write_json(golden_dir / "golden_claims_professional.json", prof_claims)
    _write_json(golden_dir / "golden_claims_facility.json", fac_claims)
    _write_json(golden_dir / "golden_claims_all.json", claims)

    print(f"Golden dataset created: {len(claims)} claims generated.")


def main():
    print("Generating synthetic test fixtures and golden dataset...")
    create_contracts()
    create_policies()
    create_benefits()
    create_mapping_matrix()
    create_claim_dispositions()
    create_integration_tests()
    create_golden_dataset()
    print("All fixtures generated successfully!")


if __name__ == "__main__":
    main()

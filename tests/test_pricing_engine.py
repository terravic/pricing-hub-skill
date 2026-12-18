"""Tests for Pricing Engine Calculators, Modifiers, and Router."""

from copy import deepcopy
from pathlib import Path
import pytest
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.pricing_engine.pricing_router import PricingRouter
from src.pricing_engine.percent_charges_calculator import PercentChargesCalculator
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness
from src.models.contract_models import MPPRRule
from src.models.pricing_models import ClaimLineDisposition, PricingMethodology


@pytest.fixture
def test_setup(repo_root: Path):
    cp = ContractParser()
    cp.load_directory(str(repo_root / "data" / "contracts"))
    contract = cp.get_contract_by_id("CTR-COMM-2026")

    pp = PolicyParser()
    pp.load_directory(str(repo_root / "data" / "policies"))
    policies = list(pp.policies.values())

    router = PricingRouter()
    return {"contract": contract, "policies": policies, "router": router}


def test_standard_fee_schedule_pricing(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-FS-01",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="I10",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0)],
        total_billed_amount=250.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.total_allowable == 165.00
    assert priced.overall_disposition == ClaimLineDisposition.PAID
    assert priced.lines[0].pricing_methodology == PricingMethodology.FEE_SCHEDULE


def test_diagnostic_split_modifiers_26_and_tc(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim_26 = Claim(
        claim_id="TEST-SPLIT-26",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="R05.9",
        lines=[ClaimLine(line_number=1, procedure_code="71046", billed_amount=150.0, modifiers=["26"])],
        total_billed_amount=150.0,
    )
    priced_26 = router.price_claim(claim_26, contract, policies)
    assert priced_26.total_allowable == 35.00

    claim_tc = Claim(
        claim_id="TEST-SPLIT-TC",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="R05.9",
        lines=[ClaimLine(line_number=1, procedure_code="71046", billed_amount=150.0, modifiers=["TC"])],
        total_billed_amount=150.0,
    )
    priced_tc = router.price_claim(claim_tc, contract, policies)
    assert priced_tc.total_allowable == 50.00


def test_mppr_surgical_reduction(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-MPPR-01",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="M23.22",
        lines=[
            ClaimLine(line_number=1, procedure_code="99214", billed_amount=300.0, modifiers=["25"]),
            ClaimLine(line_number=2, procedure_code="29881", billed_amount=3000.0),
            ClaimLine(line_number=3, procedure_code="29882", billed_amount=2800.0, modifiers=["51"]),
        ],
        total_billed_amount=6100.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.total_allowable == 2115.00
    assert priced.lines[2].allowable_amount == 700.00
    assert priced.lines[2].pricing_methodology == PricingMethodology.MPPR_SURGICAL
    assert "PAYER-RP-042, Paragraph 4.1" in priced.lines[2].policy_citations


def test_mppr_honors_units_and_custom_contract_rule(test_setup):
    router = test_setup["router"]
    contract = deepcopy(test_setup["contract"])
    contract.mppr_rule = MPPRRule(primary_percentage=1.0, secondary_percentage=0.25, tertiary_percentage=0.25)
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-MPPR-UNITS",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="M23.22",
        lines=[
            ClaimLine(line_number=1, procedure_code="29881", billed_amount=3000.0, units=1.0),
            ClaimLine(line_number=2, procedure_code="29882", billed_amount=5600.0, units=2.0, modifiers=["51"]),
        ],
        total_billed_amount=8600.0,
    )
    priced = router.price_claim(claim, contract, policies)
    # 29881: 1250 * 1 = 1250; 29882: 1400 * 2 * 0.25 = 700 -> total 1950
    assert priced.lines[0].allowable_amount == 1250.00
    assert priced.lines[1].allowable_amount == 700.00
    assert priced.total_allowable == 1950.00


def test_inpatient_drg_and_outlier(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim_base = Claim(
        claim_id="TEST-DRG-BASE",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="M16.11",
        facility_type_code="111",
        lines=[ClaimLine(line_number=1, procedure_code="0001", revenue_code="0110", billed_amount=30000.0, drg_code="470")],
        total_billed_amount=30000.0,
    )
    priced_base = router.price_claim(claim_base, contract, policies)
    assert priced_base.total_allowable == 20475.00

    claim_outlier = Claim(
        claim_id="TEST-DRG-OUTLIER",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="M16.11",
        facility_type_code="111",
        lines=[ClaimLine(line_number=1, procedure_code="0001", revenue_code="0110", billed_amount=55000.0, drg_code="470")],
        total_billed_amount=55000.0,
    )
    priced_outlier = router.price_claim(claim_outlier, contract, policies)
    assert priced_outlier.total_allowable == 28475.00


def test_multiline_drg_not_double_counted(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-DRG-MULTI",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="M16.11",
        lines=[
            ClaimLine(line_number=1, procedure_code="0001", revenue_code="0110", billed_amount=15000.0, drg_code="470"),
            ClaimLine(line_number=2, procedure_code="0001", revenue_code="0360", billed_amount=15000.0, drg_code="470"),
        ],
        total_billed_amount=30000.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.total_allowable == 20475.00
    assert priced.lines[0].allowable_amount == 20475.00
    assert priced.lines[1].allowable_amount == 0.00


def test_per_diem_and_percent_of_charges(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    # Per diem: revenue_code 0110 without DRG ($1,800/day x 3 days = $5,400)
    per_diem_claim = Claim(
        claim_id="TEST-PER-DIEM",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="J18.9",
        lines=[ClaimLine(line_number=1, procedure_code="0001", revenue_code="0110", billed_amount=9000.0, units=3.0)],
        total_billed_amount=9000.0,
    )
    priced_pd = router.price_claim(per_diem_claim, contract, policies)
    assert priced_pd.overall_disposition == ClaimLineDisposition.PAID
    assert priced_pd.total_allowable == 5400.00
    assert priced_pd.lines[0].pricing_methodology == PricingMethodology.PER_DIEM

    # Percent of charges direct calculator test
    poc_calc = PercentChargesCalculator()
    line = ClaimLine(line_number=1, procedure_code="45378", revenue_code="0360", billed_amount=8000.0)
    allowed, meta = poc_calc.calculate_line(line, contract)
    assert allowed == 5200.00
    assert meta["methodology"] == PricingMethodology.PERCENT_OF_CHARGES


def test_bundling_edit_denial(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-BUNDLE",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="E11.9",
        lines=[
            ClaimLine(line_number=1, procedure_code="36415", billed_amount=25.0),
            ClaimLine(line_number=2, procedure_code="99000", billed_amount=30.0),
        ],
        total_billed_amount=55.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.lines[0].allowable_amount == 15.00
    assert priced.lines[1].allowable_amount == 0.00
    assert priced.lines[1].disposition == ClaimLineDisposition.DENIED
    assert priced.lines[1].denial_reason_code == "CO-97"


def test_modifier_25_enforced_for_same_day_em_with_surgery(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-NO-MOD25",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="M23.22",
        lines=[
            ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0, modifiers=[]),
            ClaimLine(line_number=2, procedure_code="29881", billed_amount=3000.0),
        ],
        total_billed_amount=3250.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.lines[0].disposition == ClaimLineDisposition.DENIED
    assert priced.lines[0].denial_reason_code == "CO-16"
    assert priced.lines[0].allowable_amount == 0.00
    assert priced.lines[1].allowable_amount == 1250.00
    assert priced.total_allowable == 1250.00


def test_timely_filing_denial(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    claim = Claim(
        claim_id="TEST-TIMELY",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="I10",
        filing_date="2026-07-01",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0, service_date="2026-01-15")],
        total_billed_amount=250.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.total_allowable == 0.00
    assert priced.overall_disposition == ClaimLineDisposition.DENIED
    assert priced.lines[0].denial_reason_code == "CO-29"


def test_router_scope_gate_bad_date_and_effective_date_fail_closed(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    # 1. Direct DENTAL claim rejected by PricingRouter scope gate
    dental = Claim(
        claim_id="TEST-DIRECT-DENTAL",
        claim_type=ClaimType.DENTAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="K02.9",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0)],
        total_billed_amount=250.0,
    )
    priced_dental = router.price_claim(dental, contract, policies)
    assert priced_dental.overall_disposition == ClaimLineDisposition.DENIED
    assert priced_dental.total_allowable == 0.00
    assert priced_dental.lines[0].denial_reason_code == "CO-16"

    # 2. Invalid service_date fails closed
    bad_date = Claim(
        claim_id="TEST-BAD-DATE",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="I10",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0, service_date="not-a-date")],
        total_billed_amount=250.0,
    )
    priced_bad = router.price_claim(bad_date, contract, policies)
    assert priced_bad.overall_disposition == ClaimLineDisposition.DENIED
    assert priced_bad.total_allowable == 0.00

    # 3. Timely claim from 2024 against 2026 contract fails closed (effective window)
    out_of_window = Claim(
        claim_id="TEST-2024",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="I10",
        filing_date="2024-02-01",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0, service_date="2024-01-15")],
        total_billed_amount=250.0,
    )
    priced_oow = router.price_claim(out_of_window, contract, policies)
    assert priced_oow.overall_disposition == ClaimLineDisposition.DENIED
    assert priced_oow.lines[0].denial_reason_code == "CO-16"
    assert priced_oow.total_allowable == 0.00


def test_high_dollar_suspension_boundary_and_untimely_precedence(test_setup):
    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = test_setup["policies"]

    # > $100,000 suspended
    claim = Claim(
        claim_id="TEST-HIGH-DOLLAR",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="I21.09",
        lines=[ClaimLine(line_number=1, procedure_code="0001", revenue_code="0200", billed_amount=125000.0, drg_code="871")],
        total_billed_amount=125000.0,
    )
    priced = router.price_claim(claim, contract, policies)
    assert priced.total_allowable == 0.00
    assert priced.overall_disposition == ClaimLineDisposition.SUSPENDED

    # Exactly $100,000.00 is NOT > $100,000, so it adjudicates normally
    exact_100k = Claim(
        claim_id="TEST-EXACT-100K",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="I21.09",
        lines=[ClaimLine(line_number=1, procedure_code="0001", revenue_code="0200", billed_amount=100000.0, drg_code="871")],
        total_billed_amount=100000.0,
    )
    priced_100k = router.price_claim(exact_100k, contract, policies)
    assert priced_100k.overall_disposition == ClaimLineDisposition.PAID
    assert priced_100k.total_allowable > 0.0

    # Untimely AND > $100,000 -> DENIED (CO-29), NOT SUSPENDED
    untimely_hd = Claim(
        claim_id="TEST-UNTIMELY-HD",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="I21.09",
        filing_date="2026-07-01",
        lines=[ClaimLine(line_number=1, procedure_code="0001", revenue_code="0200", billed_amount=125000.0, drg_code="871", service_date="2026-01-15")],
        total_billed_amount=125000.0,
    )
    priced_uhd = router.price_claim(untimely_hd, contract, policies)
    assert priced_uhd.overall_disposition == ClaimLineDisposition.DENIED
    assert priced_uhd.lines[0].denial_reason_code == "CO-29"


def test_router_metadata_drg_fallback_and_multi_mod25_policies(test_setup):
    from src.models.policy_models import PolicyRule, PolicyType, RuleAction

    router = test_setup["router"]
    contract = test_setup["contract"]
    policies = list(test_setup["policies"])

    # 1. Claim-level metadata drg_code prices DRG once across multi-line encounter (parity with DRGFacilityCalculator)
    claim_meta_drg = Claim(
        claim_id="TEST-META-DRG",
        claim_type=ClaimType.FACILITY,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1548291034",
        rendering_provider_npi="1548291034",
        principal_diagnosis="M16.11",
        lines=[
            ClaimLine(line_number=1, procedure_code="0001", revenue_code="0110", billed_amount=15000.0),
            ClaimLine(line_number=2, procedure_code="0001", revenue_code="0360", billed_amount=15000.0),
        ],
        total_billed_amount=30000.0,
        metadata={"drg_code": "470"},
    )
    priced_drg = router.price_claim(claim_meta_drg, contract, policies)
    assert priced_drg.total_allowable == 20475.00
    assert priced_drg.lines[0].pricing_methodology == PricingMethodology.DRG_CASE_RATE
    assert priced_drg.lines[1].allowable_amount == 0.00

    # 2. Second Modifier -25 policy adds its target E&M codes to the compiled index
    extra_mod25 = PolicyRule(
        policy_id="PAYER-RP-110",
        policy_title="New Patient E&M Modifier -25",
        policy_type=PolicyType.COMMERCIAL_REIMBURSEMENT,
        paragraph_id="Paragraph 1.1",
        target_procedure_codes=["99204"],
        rule_action=RuleAction.ALLOW,
        citation_text="PAYER-RP-110",
        rule_description="Requires mod 25 for 99204 with same-day surgery",
        required_modifiers=["25"],
        denial_carc="CO-16",
    )
    claim_99204 = Claim(
        claim_id="TEST-MOD25-SECOND-POL",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-COMM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="M23.22",
        lines=[
            ClaimLine(line_number=1, procedure_code="99204", billed_amount=300.0, modifiers=[]),
            ClaimLine(line_number=2, procedure_code="29881", billed_amount=3000.0),
        ],
        total_billed_amount=3300.0,
    )
    priced_99204 = router.price_claim(claim_99204, contract, policies + [extra_mod25])
    assert priced_99204.lines[0].disposition == ClaimLineDisposition.DENIED
    assert priced_99204.lines[0].denial_reason_code == "CO-16"

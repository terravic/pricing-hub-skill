"""Tests for Inter-Cog Pipeline Interactions and Handshakes."""

import json
from pathlib import Path
import pytest
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.cogs.member_cog import MemberPickCog
from src.cogs.benefit_cog import BenefitAccumulatorCog
from src.cogs.contract_cog import ContractPickCog
from src.cogs.pricing_cog import PricingEngineCog


@pytest.fixture
def cog_pipeline(repo_root: Path):
    cp = ContractParser()
    cp.load_directory(str(repo_root / "data" / "contracts"))

    pp = PolicyParser()
    pp.load_directory(str(repo_root / "data" / "policies"))

    benefits_path = str(repo_root / "data" / "benefits" / "member_benefits_accumulators.json")
    mem_cog = MemberPickCog(benefits_path)
    ben_cog = BenefitAccumulatorCog(benefits_path)
    ctr_cog = ContractPickCog(cp)
    pri_cog = PricingEngineCog(cp, pp)

    return {
        "member_cog": mem_cog,
        "benefit_cog": ben_cog,
        "contract_cog": ctr_cog,
        "pricing_cog": pri_cog,
    }


def test_cog_handshake_commercial_arthroscopy(cog_pipeline):
    mem_cog = cog_pipeline["member_cog"]
    ben_cog = cog_pipeline["benefit_cog"]
    ctr_cog = cog_pipeline["contract_cog"]
    pri_cog = cog_pipeline["pricing_cog"]

    m_ctx = mem_cog.resolve_member("MEM-COMM-001")
    assert m_ctx is not None
    assert m_ctx["line_of_business"] == "COMMERCIAL"

    b_ctx = ben_cog.evaluate_benefits("MEM-COMM-001")
    assert b_ctx is not None
    assert b_ctx["deductible_remaining"] == 500.00
    assert b_ctx["in_network_tier"] == "TIER_1"

    c_ctx = ctr_cog.resolve_contract("1982730192", m_ctx["line_of_business"], service_type="PROFESSIONAL")
    assert c_ctx is not None
    assert c_ctx["resolved_contract_id"] == "CTR-COMM-2026"
    assert c_ctx["pricing_methodology"] == "FEE_SCHEDULE"

    res = pri_cog.execute_pricing(
        claim_id="COG-TEST-001",
        member_context=m_ctx,
        benefit_context=b_ctx,
        contract_context=c_ctx,
        line_data={"procedure_code": "29881", "billed_amount": 3500.00},
    )
    assert res["calculated_allowable"] == 1250.00
    assert res["overall_disposition"] == "PAID"
    # benefit_context applied: $500 deductible + 20% of remaining $750 ($150) = $650 member resp
    assert res["member_responsibility"] == 650.00
    assert res["plan_paid_amount"] == 600.00
    assert res["benefit_tier"] == "TIER_1"
    assert len(res["contract_citations"]) >= 1


def test_cog_handshake_medicare_drg(cog_pipeline):
    mem_cog = cog_pipeline["member_cog"]
    ben_cog = cog_pipeline["benefit_cog"]
    ctr_cog = cog_pipeline["contract_cog"]
    pri_cog = cog_pipeline["pricing_cog"]

    m_ctx = mem_cog.resolve_member("MEM-MED-042")
    assert m_ctx is not None
    assert m_ctx["line_of_business"] == "MEDICARE"

    b_ctx = ben_cog.evaluate_benefits("MEM-MED-042")
    assert b_ctx["deductible_remaining"] == 0.00

    c_ctx = ctr_cog.resolve_contract("1649201948", m_ctx["line_of_business"], drg_code="470")
    assert c_ctx is not None
    assert c_ctx["resolved_contract_id"] == "CTR-MED-ADV-2026"
    assert c_ctx["pricing_methodology"] == "DRG_CASE_RATE"

    res = pri_cog.execute_pricing(
        claim_id="COG-TEST-002",
        member_context=m_ctx,
        benefit_context=b_ctx,
        contract_context=c_ctx,
        line_data={"drg_code": "470", "billed_amount": 25000.00},
    )
    assert res["calculated_allowable"] == 14040.00
    assert res["overall_disposition"] == "PAID"


def test_all_five_cog_integration_fixtures(cog_pipeline, repo_root: Path):
    """Validates COG-INT-001 through COG-INT-005 end-to-end against fixture expectations."""
    fixture_path = repo_root / "data" / "integration_tests" / "cog_integration_test_file.json"
    with open(fixture_path, "r", encoding="utf-8") as f:
        cases = json.load(f)
    assert len(cases) == 5

    for tc in cases:
        m_ctx = cog_pipeline["member_cog"].resolve_member(tc["member_id"])
        assert m_ctx is not None
        assert m_ctx["line_of_business"] == tc["expected_lob"]

        b_ctx = cog_pipeline["benefit_cog"].evaluate_benefits(tc["member_id"])
        assert b_ctx is not None
        assert b_ctx["deductible_remaining"] == tc["deductible_remaining"]

        c_ctx = cog_pipeline["contract_cog"].resolve_contract(
            tc["provider_id"],
            m_ctx["line_of_business"],
            service_type=tc["service_type"],
            drg_code=tc["drg_code"] or None,
            revenue_code=tc["revenue_code"] or None,
        )
        assert c_ctx is not None
        assert c_ctx["resolved_contract_id"] == tc["resolved_contract_id"]

        res = cog_pipeline["pricing_cog"].execute_pricing(
            claim_id=tc["test_case_id"],
            member_context=m_ctx,
            benefit_context=b_ctx,
            contract_context=c_ctx,
            line_data=tc,
        )
        assert res["calculated_allowable"] == tc["expected_allowable"], tc["test_case_id"]
        assert res["overall_disposition"] == tc["expected_disposition"], tc["test_case_id"]
        assert res["pricing_methodology"] == tc["pricing_methodology"], tc["test_case_id"]


def test_member_and_benefit_cogs_fail_closed_on_missing_file(tmp_path: Path):
    missing = str(tmp_path / "does_not_exist.json")
    with pytest.raises(FileNotFoundError):
        MemberPickCog(missing)
    with pytest.raises(FileNotFoundError):
        BenefitAccumulatorCog(missing)
    # Explicit empty string override must also fail closed (not fall back to default file)
    with pytest.raises(FileNotFoundError):
        MemberPickCog("")
    with pytest.raises(FileNotFoundError):
        BenefitAccumulatorCog("")
    # Non-object JSON must fail closed
    list_file = tmp_path / "list_benefits.json"
    list_file.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        MemberPickCog(str(list_file))


def test_cog_methodology_parity_and_cost_share_bounds(cog_pipeline):
    # Inpatient revenue code 0110 without DRG resolves to PER_DIEM (matching PricingRouter)
    c_ctx = cog_pipeline["contract_cog"].resolve_contract(
        "1548291034", "COMMERCIAL", service_type="FACILITY_INPATIENT", revenue_code="0110"
    )
    assert c_ctx is not None
    assert c_ctx["pricing_methodology"] == "PER_DIEM"

    m_ctx = cog_pipeline["member_cog"].resolve_member("MEM-COMM-001")
    prof_ctx = cog_pipeline["contract_cog"].resolve_contract("1982730192", "COMMERCIAL", service_type="PROFESSIONAL")
    # Out-of-range coinsurance > 1.0 is clamped so member_responsibility never exceeds allowable
    res = cog_pipeline["pricing_cog"].execute_pricing(
        claim_id="COG-BOUNDS",
        member_context=m_ctx,
        benefit_context={"deductible_remaining": 0.0, "coinsurance_percentage": 1.5, "in_network_tier": "TIER_1"},
        contract_context=prof_ctx,
        line_data={"procedure_code": "99214", "billed_amount": 250.0},
    )
    assert res["member_responsibility"] == 165.00
    assert res["plan_paid_amount"] == 0.00

    # Non-finite cost-share input fails closed
    with pytest.raises(ValueError):
        cog_pipeline["pricing_cog"].execute_pricing(
            claim_id="COG-NAN",
            member_context=m_ctx,
            benefit_context={"deductible_remaining": float("nan"), "coinsurance_percentage": 0.2},
            contract_context=prof_ctx,
            line_data={"procedure_code": "99214", "billed_amount": 250.0},
        )

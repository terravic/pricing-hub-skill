"""Tests for Contract, Policy, and Claim Ingestion Subsystem."""

import csv
import json
import subprocess
from pathlib import Path
import pytest
from src.ingestion._io import list_directory_files
from src.ingestion.contract_parser import ContractParser
from src.ingestion.policy_parser import PolicyParser
from src.ingestion.x12_claim_loader import X12ClaimLoader
from src.models.claim_models import Claim, ClaimLine, ClaimType, LineOfBusiness
from src.models.contract_models import ContractRateCard, MPPRRule
from src.pricing_engine.pricing_router import PricingRouter
from src.models.pricing_models import ClaimLineDisposition


def test_contract_ingestion_valid(repo_root: Path):
    parser = ContractParser()
    res = parser.load_directory(str(repo_root / "data" / "contracts"))
    assert res["loaded"] == 3
    assert res["failed"] == 0
    assert "CTR-COMM-2026" in res["contracts"]
    assert "CTR-MED-ADV-2026" in res["contracts"]
    assert "CTR-MCD-MCO-2026" in res["contracts"]

    comm = parser.get_contract_by_id("CTR-COMM-2026")
    assert comm is not None
    assert comm.fee_schedule["99214"] == 165.00
    assert "470" in comm.drg_rules
    assert comm.drg_rules["470"].base_rate == 10500.00


def test_contract_parser_fails_closed_on_negative_rates_bad_dates_and_overlaps(tmp_path: Path):
    parser = ContractParser()

    # 1. Negative fee schedule rate must NOT register contract
    neg_file = tmp_path / "neg.json"
    neg_file.write_text(json.dumps({
        "contract_id": "CTR-BAD-NEG",
        "contract_name": "Bad Neg Contract",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["1111111111"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {"99214": -500.0},
    }), encoding="utf-8")
    card, errs = parser.parse_file(str(neg_file))
    assert card is None
    assert any("Negative rate" in e for e in errs)
    assert parser.get_contract_by_id("CTR-BAD-NEG") is None
    assert parser.get_contract_for_provider("1111111111") is None

    # 2. Non-dict / null JSON must fail cleanly without TypeError
    null_file = tmp_path / "null.json"
    null_file.write_text("null", encoding="utf-8")
    card, errs = parser.parse_file(str(null_file))
    assert card is None
    assert any("must be a JSON/YAML object" in e for e in errs)

    # 3. Reversed effective dates must fail closed
    bad_dates = tmp_path / "bad_dates.json"
    bad_dates.write_text(json.dumps({
        "contract_id": "CTR-BAD-DATES",
        "contract_name": "Bad Dates",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["2222222222"],
        "effective_start": "2026-12-31",
        "effective_end": "2026-01-01",
    }), encoding="utf-8")
    card, errs = parser.parse_file(str(bad_dates))
    assert card is None
    assert any("effective_start" in e for e in errs)

    # 4. Overlapping effective dates for same NPI + LOB must fail closed
    ok_file = tmp_path / "ok.json"
    ok_file.write_text(json.dumps({
        "contract_id": "CTR-OK-1",
        "contract_name": "Valid 2026",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["3333333333"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {"99214": 165.0},
    }), encoding="utf-8")
    c1, e1 = parser.parse_file(str(ok_file))
    assert c1 is not None and e1 == []

    overlap_file = tmp_path / "overlap.json"
    overlap_file.write_text(json.dumps({
        "contract_id": "CTR-OVERLAP-2",
        "contract_name": "Overlapping 2026",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["3333333333"],
        "effective_start": "2026-06-01",
        "effective_end": "2027-05-31",
        "fee_schedule": {"99214": 170.0},
    }), encoding="utf-8")
    c2, e2 = parser.parse_file(str(overlap_file))
    assert c2 is None
    assert any("overlap" in e.lower() for e in e2)
    assert parser.get_contract_by_id("CTR-OVERLAP-2") is None

    # 5. Non-finite YAML/JSON rates (NaN / Inf) must fail closed
    nan_yaml = tmp_path / "nan_rates.yaml"
    nan_yaml.write_text(
        "contract_id: CTR-NAN\n"
        "contract_name: Non-Finite Rates\n"
        "line_of_business: COMMERCIAL\n"
        "provider_npi_list: ['5555555555']\n"
        "effective_start: '2026-01-01'\n"
        "effective_end: '2026-12-31'\n"
        "fee_schedule:\n"
        "  '99214': .nan\n"
        "  '99215': .inf\n"
        "drg_rules:\n"
        "  '470':\n"
        "    drg_code: '470'\n"
        "    description: Bad DRG\n"
        "    base_rate: .nan\n"
        "    relative_weight: 1.5\n"
        "percent_of_charges_rules:\n"
        "  - category: Bad POC\n"
        "    revenue_code_prefix: '0270'\n"
        "    percent_allowable: .nan\n"
        "mppr_rule:\n"
        "  secondary_percentage: .nan\n",
        encoding="utf-8",
    )
    c_nan, e_nan = parser.parse_file(str(nan_yaml))
    assert c_nan is None
    assert len(e_nan) >= 5
    assert parser.get_contract_by_id("CTR-NAN") is None


def test_contract_mppr_rule_preserved_on_parse_and_roundtrip(tmp_path: Path):
    parser = ContractParser()
    mppr_file = tmp_path / "custom_mppr.json"
    mppr_file.write_text(json.dumps({
        "contract_id": "CTR-MPPR-CUSTOM",
        "contract_name": "Custom MPPR",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["4444444444"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {"29881": 1000.0, "29882": 800.0},
        "mppr_rule": {
            "primary_percentage": 1.0,
            "secondary_percentage": 0.25,
            "tertiary_percentage": 0.20,
        },
    }), encoding="utf-8")
    card, errs = parser.parse_file(str(mppr_file))
    assert card is not None and errs == []
    assert card.mppr_rule == MPPRRule(primary_percentage=1.0, secondary_percentage=0.25, tertiary_percentage=0.20)

    roundtrip = ContractRateCard.from_dict(card.to_dict())
    assert roundtrip.mppr_rule == card.mppr_rule


def test_policy_ingestion_valid(repo_root: Path):
    parser = PolicyParser()
    res = parser.load_directory(str(repo_root / "data" / "policies"))
    assert res["loaded_rules"] >= 6
    assert res["failed_files"] == 0

    mppr_pol = parser.get_policy("PAYER-RP-042")
    assert mppr_pol is not None
    assert mppr_pol.paragraph_id == "Paragraph 4.1"
    assert "29881" in mppr_pol.target_procedure_codes

    cardiac_rules = parser.get_rules_for_procedure("93000")
    assert len(cardiac_rules) == 1
    assert cardiac_rules[0].policy_id == "CMS-NCD-220.4"

    # Reloading does not duplicate code_to_policies entries
    parser.load_directory(str(repo_root / "data" / "policies"))
    assert len(parser.get_rules_for_procedure("93000")) == 1


def test_policy_parser_handles_pdf_and_malformed_inputs(repo_root: Path, tmp_path: Path):
    parser = PolicyParser()
    rules, errs = parser.parse_file(
        str(repo_root / "data" / "policies" / "CMS_NCD_220_4_Cardiac_Diagnostic_Ultrasound.pdf")
    )
    assert errs == []
    assert len(rules) == 1
    assert rules[0].policy_id == "CMS-NCD-220.4"

    # Missing rule_description and invalid enum return errors cleanly
    bad_pol = tmp_path / "bad_policy.json"
    bad_pol.write_text(json.dumps([
        {
            "policy_id": "BAD-1",
            "policy_title": "Missing Desc",
            "policy_type": "CMS_NCD",
            "paragraph_id": "P1",
            "rule_action": "ALLOW",
            "citation_text": "Cite",
        },
        {
            "policy_id": "BAD-2",
            "policy_title": "Bad Enum",
            "policy_type": "NOT_A_TYPE",
            "paragraph_id": "P2",
            "rule_action": "ALLOW",
            "citation_text": "Cite",
            "rule_description": "Desc",
        },
    ]), encoding="utf-8")
    rules, errs = parser.parse_file(str(bad_pol))
    assert rules == []
    assert any("rule_description" in e for e in errs)
    assert any("policy_type" in e for e in errs)

    null_pol = tmp_path / "null_pol.json"
    null_pol.write_text("null", encoding="utf-8")
    rules, errs = parser.parse_file(str(null_pol))
    assert rules == []
    assert any("must be a JSON/YAML object or array" in e for e in errs)


def test_scope_enforcement_accepts_supported_claims():
    loader = X12ClaimLoader()
    valid_claim = Claim(
        claim_id="CLM-VALID-01",
        claim_type=ClaimType.PROFESSIONAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="I10",
        lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=250.0)],
        total_billed_amount=250.0,
    )
    claim, err = loader.load_claim_from_dict(valid_claim.to_dict())
    assert claim is not None
    assert err is None


def test_scope_enforcement_rejects_dental_vision_pharmacy():
    loader = X12ClaimLoader()

    dental = Claim(
        claim_id="CLM-DENT-01",
        claim_type=ClaimType.DENTAL,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="K02.9",
        lines=[ClaimLine(line_number=1, procedure_code="D0120", billed_amount=80.0)],
        total_billed_amount=80.0,
    )
    c_dent, err_dent = loader.load_claim_from_dict(dental.to_dict())
    assert c_dent is None
    assert "REJECT_UNSUPPORTED_LOB_EXCLUSION" in err_dent
    assert "DENTAL" in err_dent

    vision = Claim(
        claim_id="CLM-VIS-01",
        claim_type=ClaimType.VISION,
        line_of_business=LineOfBusiness.COMMERCIAL,
        member_id="MEM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="H52.1",
        lines=[ClaimLine(line_number=1, procedure_code="V2020", billed_amount=150.0)],
        total_billed_amount=150.0,
    )
    c_vis, err_vis = loader.load_claim_from_dict(vision.to_dict())
    assert c_vis is None
    assert "REJECT_UNSUPPORTED_LOB_EXCLUSION" in err_vis

    pharm = Claim(
        claim_id="CLM-RX-01",
        claim_type=ClaimType.PHARMACY,
        line_of_business=LineOfBusiness.MEDICARE,
        member_id="MEM-001",
        billing_provider_npi="1982730192",
        rendering_provider_npi="1982730192",
        principal_diagnosis="E11.9",
        lines=[ClaimLine(line_number=1, procedure_code="0002458", billed_amount=45.0)],
        total_billed_amount=45.0,
    )
    c_rx, err_rx = loader.load_claim_from_dict(pharm.to_dict())
    assert c_rx is None
    assert "REJECT_UNSUPPORTED_LOB_EXCLUSION" in err_rx


def test_contract_pdf_parsing(repo_root: Path):
    parser = ContractParser()
    card, errs = parser.parse_file(str(repo_root / "data" / "contracts" / "commercial_provider_contract.pdf"))
    assert card is not None
    assert errs == []
    assert card.contract_id == "CTR-COMM-2026"
    assert card.fee_schedule["99214"] == 165.00
    assert "commercial_provider_contract.pdf" in card.contract_clauses.get("PDF_DOCUMENT_SOURCE", "")


def test_x12_to_json_loop_structure_loading(repo_root: Path):
    loader = X12ClaimLoader()
    claims, rejected, errs = loader.load_claims_file(
        str(repo_root / "data" / "claims_x12" / "sample_parsed_x12_loops.json")
    )
    assert errs == []
    assert rejected == []
    assert len(claims) == 1
    c = claims[0]
    assert c.claim_id == "CLM-X12-PARSED-001"
    assert c.claim_type == ClaimType.PROFESSIONAL
    assert c.line_of_business == LineOfBusiness.COMMERCIAL
    assert c.member_id == "MEM-COMM-001"
    assert c.lines[0].procedure_code == "99214"
    assert c.lines[0].billed_amount == 250.00


def test_x12_json_loop_fails_closed_on_unknown_lob_and_type(tmp_path: Path):
    loader = X12ClaimLoader()
    bad_loops = tmp_path / "bad_loops.json"
    bad_loops.write_text(json.dumps([
        {
            "claim_type": "PROFESSIONAL",
            "line_of_business": "WORKERS_COMP",
            "loop_2300": {"claim_id": "CLM-WC-1", "total_charge_amount": 250.0},
            "loop_2400": [],
        },
        {
            "claim_type": "UNKNOWN_FORM",
            "line_of_business": "COMMERCIAL",
            "loop_2300": {"claim_id": "CLM-UNK-1", "total_charge_amount": 250.0},
            "loop_2400": [],
        },
        "not-a-dict",
    ]), encoding="utf-8")
    claims, rejected, errs = loader.load_claims_file(str(bad_loops))
    assert claims == []
    assert rejected == []
    assert len(errs) == 3
    assert "CLM-WC-1" in errs[0]
    assert "CLM-UNK-1" in errs[1]


def test_combined_integration_matrix_columns(repo_root: Path):
    csv_path = repo_root / "data" / "integration_tests" / "cog_integration_test_file.csv"
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames
        assert headers is not None
        assert "member_id" in headers
        assert "provider_id" in headers
        assert "service_type" in headers
        assert "service_date" in headers
        assert "pricing_methodology" in headers
        assert "expected_allowable" in headers
        rows = list(reader)
        assert len(rows) >= 5


def test_gitignore_does_not_ignore_required_csv_fixtures(repo_root: Path):
    for rel in (
        "data/integration_tests/cog_integration_test_file.csv",
        "data/mapping_matrix/rule_to_policy_matrix.csv",
    ):
        assert (repo_root / rel).exists(), f"Missing CSV fixture: {rel}"
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "check-ignore", rel],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 1, f"{rel} is unexpectedly gitignored: {proc.stdout}"


def test_single_raw_837p_x12_file_ingestion(repo_root: Path):
    loader = X12ClaimLoader()
    claims, rejected, errs = loader.load_claims_file(
        str(repo_root / "data" / "claims_x12" / "sample_837p_professional.x12")
    )
    assert len(errs) == 0
    assert len(rejected) == 0
    assert len(claims) == 1
    c = claims[0]
    assert c.claim_id == "CLM-COMM-PROF-001"
    assert c.claim_type == ClaimType.PROFESSIONAL
    assert c.billing_provider_npi == "1982730192"
    assert c.member_id == "MEM-COMM-001"
    assert c.filing_date == "2026-01-15"
    assert c.total_billed_amount == 250.00
    assert len(c.lines) == 1
    assert c.lines[0].procedure_code == "99214"
    assert c.lines[0].billed_amount == 250.00
    assert c.lines[0].service_date == "2026-01-15"


def test_single_raw_837i_x12_file_ingestion(repo_root: Path):
    loader = X12ClaimLoader()
    claims, rejected, errs = loader.load_claims_file(
        str(repo_root / "data" / "claims_x12" / "sample_837i_facility.x12")
    )
    assert len(errs) == 0
    assert len(rejected) == 0
    assert len(claims) == 1
    c = claims[0]
    assert c.claim_id == "CLM-COMM-FAC-026"
    assert c.claim_type == ClaimType.FACILITY
    assert c.billing_provider_npi == "1548291034"
    assert c.total_billed_amount == 35000.00
    assert c.admission_date == "2026-01-10"
    assert c.discharge_date == "2026-01-14"
    assert len(c.lines) == 1
    assert c.lines[0].revenue_code == "0110"
    assert c.lines[0].service_date == "2026-01-10"


def test_single_raw_837d_x12_file_rejection(repo_root: Path):
    loader = X12ClaimLoader()
    claims, rejected, errs = loader.load_claims_file(
        str(repo_root / "data" / "claims_x12" / "sample_837d_dental_excluded.x12")
    )
    assert len(claims) == 0
    assert len(rejected) == 1
    assert len(loader.scope_rejected_claims) == 1
    assert rejected[0]["claim_id"] == "CLM-DENT-EXCLUDED-01"
    assert "REJECT_UNSUPPORTED_LOB_EXCLUSION" in rejected[0]["reason"]
    assert "DENTAL" in rejected[0]["reason"]


def test_raw_x12_dtp472_after_sv1_bht_medicaid_abf_and_multi_claim(repo_root: Path, tmp_path: Path):
    # 1. Untimely Medicaid 837P: DTP*472 after SV1 + BHT filing date + MEDICAID-* member ID
    untimely_x12 = tmp_path / "untimely_mcd.x12"
    untimely_x12.write_text(
        "ST*837*0001*005010X222A1~"
        "BHT*0019*00*CLM-MCD-LATE*20260128*1200*CH~"
        "NM1*41*2*COMMUNITY CLINIC*****XX*1382910492~"
        "NM1*IL*1*DOE*JANE****MI*MEDICAID-071~"
        "CLM*CLM-MCD-LATE*125.00***11:B:1*Y*A*Y*Y~"
        "HI*ABK:M1611*ABF:I10~"
        "LX*1~"
        "SV1*HC:99213*125.00*UN*1***1~"
        "DTP*472*D8*20250610~"
        "SE*10*0001~",
        encoding="utf-8",
    )
    loader = X12ClaimLoader()
    claims, rejected, errs = loader.load_claims_file(str(untimely_x12))
    assert errs == [] and rejected == []
    assert len(claims) == 1
    c = claims[0]
    assert c.line_of_business == LineOfBusiness.MEDICAID
    assert c.filing_date == "2026-01-28"
    assert c.lines[0].service_date == "2025-06-10"
    assert c.principal_diagnosis == "M1611"
    assert c.secondary_diagnoses == ["I10"]
    assert c.metadata.get("drg_code") is None  # ABF is ICD-10 secondary diag, NOT DRG!

    cp = ContractParser()
    cp.load_directory(str(repo_root / "data" / "contracts"))
    mcd_contract = cp.get_contract_by_id("CTR-MCD-MCO-2026")
    priced = PricingRouter().price_claim(c, mcd_contract)
    assert priced.overall_disposition == ClaimLineDisposition.DENIED
    assert priced.lines[0].denial_reason_code == "CO-29"
    assert priced.total_allowable == 0.0

    # 2. Multi-claim X12 file must produce 2 distinct Claim objects
    multi_x12 = tmp_path / "multi.x12"
    multi_x12.write_text(
        "ST*837*0001*005010X222A1~"
        "BHT*0019*00*BATCH*20260201*1200*CH~"
        "NM1*41*2*CLINIC*****XX*1982730192~"
        "NM1*IL*1*ONE*A****MI*MEM-COMM-001~"
        "CLM*CLM-MULTI-1*250.00~"
        "SV1*HC:99214*250.00*UN*1***1~"
        "DTP*472*D8*20260110~"
        "CLM*CLM-MULTI-2*300.00~"
        "SV1*HC:99215*300.00*UN*1***1~"
        "DTP*472*D8*20260115~"
        "SE*11*0001~",
        encoding="utf-8",
    )
    claims2, rejected2, errs2 = loader.load_claims_file(str(multi_x12))
    assert errs2 == [] and rejected2 == []
    assert [cl.claim_id for cl in claims2] == ["CLM-MULTI-1", "CLM-MULTI-2"]
    assert claims2[0].lines[0].service_date == "2026-01-10"
    assert claims2[1].lines[0].service_date == "2026-01-15"


def test_parsers_bom_handling_and_schema_boundary_validation(tmp_path: Path):
    # 1. ContractParser: reject invalid DRG outlier fields, non-str POC prefix, non-dict clauses, empty dir
    cp = ContractParser()
    assert "dir" in cp.load_directory("")["errors"]

    bad_contract = tmp_path / "bad_drg_poc.yaml"
    bad_contract.write_text(
        "contract_id: CTR-BAD-SCHEMA\n"
        "contract_name: Bad Schema\n"
        "line_of_business: COMMERCIAL\n"
        "effective_start: '2026-01-01'\n"
        "effective_end: '2026-12-31'\n"
        "drg_rules:\n"
        "  '470':\n"
        "    drg_code: '470'\n"
        "    description: Hip\n"
        "    base_rate: 10000\n"
        "    relative_weight: 1.5\n"
        "    outlier_threshold: .nan\n"
        "    outlier_marginal_rate: 1.5\n"
        "percent_of_charges_rules:\n"
        "  - category: Supplies\n"
        "    revenue_code_prefix: 270\n"
        "    percent_allowable: 0.6\n"
        "contract_clauses:\n"
        "  - not-a-dict\n",
        encoding="utf-8",
    )
    card, errs = cp.parse_file(str(bad_contract))
    assert card is None
    assert any("outlier_threshold" in e for e in errs)
    assert any("revenue_code_prefix" in e for e in errs)
    assert any("contract_clauses" in e for e in errs)

    # UTF-8 BOM contract JSON parses cleanly
    bom_contract = tmp_path / "bom_contract.json"
    bom_contract.write_bytes(("\ufeff" + json.dumps({
        "contract_id": "CTR-BOM-1",
        "contract_name": "BOM Contract",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["1111111111"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {"99214": 150.0},
    })).encode("utf-8"))
    bom_card, bom_errs = cp.parse_file(str(bom_contract))
    assert bom_card is not None and bom_errs == []

    # 2. PolicyParser: reject null/str list fields, bad timely_filing_limit_days, empty dir
    pp = PolicyParser()
    assert "dir" in pp.load_directory("")["errors"]

    bad_policy = tmp_path / "bad_policy_types.json"
    bad_policy.write_text(json.dumps([
        {
            "policy_id": "POL-BAD-LIST",
            "policy_title": "Bad Lists",
            "policy_type": "CMS_NCD",
            "paragraph_id": "P1",
            "rule_action": "ALLOW",
            "citation_text": "Cite",
            "rule_description": "Desc",
            "target_procedure_codes": "93000",
            "required_modifiers": None,
            "timely_filing_limit_days": True,
        }
    ]), encoding="utf-8")
    rules, p_errs = pp.parse_file(str(bad_policy))
    assert rules == []
    assert any("target_procedure_codes" in e for e in p_errs)
    assert any("required_modifiers" in e for e in p_errs)
    assert any("timely_filing_limit_days" in e for e in p_errs)

    # 3. X12ClaimLoader: BOM raw 837D starting with ST* still rejected as DENTAL; BOM JSON & null/zero/NaN edges
    bom_x12 = tmp_path / "bom_dental.x12"
    bom_x12.write_bytes(
        "\ufeffST*837*0001*005010X224A2~BHT*0019*00*D1*20260115*1200*CH~CLM*CLM-BOM-DENT*85~SV3*AD:D0120*85**1~SE*4*0001~".encode("utf-8")
    )
    loader = X12ClaimLoader()
    claims, rejected, errs = loader.load_claims_file(str(bom_x12))
    assert errs == [] and claims == [] and len(rejected) == 1
    assert "DENTAL" in rejected[0]["reason"]

    bom_loops = tmp_path / "bom_loops.json"
    bom_loops.write_bytes(("\ufeff" + json.dumps([
        {
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "loop_2010aa": None,
            "loop_2010ba": None,
            "loop_2300": {"claim_id": "CLM-ZERO-UNITS", "total_charge_amount": 0.0, "clm_02": 999.0},
            "loop_2400": [{"sv1": {"procedure_code": "99214", "charge_amount": 0.0, "units": 0.0}}],
        },
        {
            "claim_id": "CLM-NAN-BILLED",
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "member_id": "MEM-1",
            "billing_provider_npi": "1982730192",
            "rendering_provider_npi": "1982730192",
            "principal_diagnosis": "I10",
            "secondary_diagnoses": None,
            "metadata": None,
            "total_billed_amount": float("nan"),
            "lines": [{"line_number": 1, "procedure_code": "99214", "billed_amount": 100.0}],
        },
    ])).encode("utf-8"))
    claims_l, rejected_l, errs_l = loader.load_claims_file(str(bom_loops))
    assert len(claims_l) == 1
    assert claims_l[0].total_billed_amount == 0.0
    assert claims_l[0].lines[0].units == 0.0
    assert len(errs_l) == 1 and "finite" in errs_l[0].lower()

    # 4. ContractParser fails closed on oversized integer rates without leaking OverflowError
    huge_rate_file = tmp_path / "huge_rate.json"
    huge_rate_file.write_text(json.dumps({
        "contract_id": "CTR-HUGE-INT",
        "contract_name": "Huge Int Contract",
        "line_of_business": "COMMERCIAL",
        "provider_npi_list": ["6666666666"],
        "effective_start": "2026-01-01",
        "effective_end": "2026-12-31",
        "fee_schedule": {"99214": 10**400},
    }), encoding="utf-8")
    huge_card, huge_errs = cp.parse_file(str(huge_rate_file))
    assert huge_card is None
    assert any("99214" in e for e in huge_errs)


def test_x12_claim_loader_file_errors_and_rejected_loop_claim_ids(tmp_path: Path):
    loader = X12ClaimLoader()

    # 1. Missing JSON and X12 files: iter_claims_file propagates FileNotFoundError; load_claims_file reports error
    missing_json = tmp_path / "does_not_exist.json"
    missing_x12 = tmp_path / "does_not_exist.x12"
    with pytest.raises(FileNotFoundError):
        list(loader.iter_claims_file(str(missing_json)))
    with pytest.raises(FileNotFoundError):
        list(loader.iter_claims_file(str(missing_x12)))
    for missing in (missing_json, missing_x12):
        claims, rejected, errs = loader.load_claims_file(str(missing))
        assert claims == [] and rejected == []
        assert len(errs) == 1 and "Claim file not found:" in errs[0]

    # 2. Malformed JSON: iter_claims_file raises JSONDecodeError; load_claims_file preserves read prefix
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        list(loader.iter_claims_file(str(malformed)))
    claims, rejected, errs = loader.load_claims_file(str(malformed))
    assert claims == [] and rejected == []
    assert len(errs) == 1 and errs[0].startswith("Failed to read claim JSON:")

    # 3. Invalid UTF-8 JSON: iter_claims_file raises UnicodeDecodeError; load_claims_file preserves read prefix
    bad_utf8 = tmp_path / "invalid_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(UnicodeDecodeError):
        list(loader.iter_claims_file(str(bad_utf8)))
    claims, rejected, errs = loader.load_claims_file(str(bad_utf8))
    assert claims == [] and rejected == []
    assert len(errs) == 1 and errs[0].startswith("Failed to read claim JSON:")

    # 4. Top-level scalar/null JSON: iter_claims_file raises ValueError; load_claims_file returns container error
    for name, raw_text in (("null.json", "null"), ("scalar.json", "42")):
        bad_root = tmp_path / name
        bad_root.write_text(raw_text, encoding="utf-8")
        with pytest.raises(ValueError, match="must be an object or array"):
            list(loader.iter_claims_file(str(bad_root)))
        claims, rejected, errs = loader.load_claims_file(str(bad_root))
        assert claims == [] and rejected == []
        assert len(errs) == 1 and "Claims JSON must be an object or array" in errs[0]

    # 5. Scope-rejected X12-loop JSON preserves claim_id from loop_2300 (claim_id and clm_01)
    rejected_loops = tmp_path / "rejected_loops.json"
    rejected_loops.write_text(json.dumps([
        {
            "claim_type": "DENTAL",
            "line_of_business": "COMMERCIAL",
            "loop_2300": {"claim_id": "CLM-LOOP-DENT-1", "total_charge_amount": 85.0},
            "loop_2400": [],
        },
        {
            "claim_type": "VISION",
            "line_of_business": "COMMERCIAL",
            "loop_2300": {"clm_01": "CLM-LOOP-VIS-2", "clm_02": 150.0},
            "loop_2400": [],
        },
    ]), encoding="utf-8")
    streamed = list(loader.iter_claims_file(str(rejected_loops)))
    assert [rec.claim_id for rec in streamed] == ["CLM-LOOP-DENT-1", "CLM-LOOP-VIS-2"]
    assert all(rec.claim is None and rec.rejection_reason is not None for rec in streamed)

    claims, rejected, errs = loader.load_claims_file(str(rejected_loops))
    assert claims == [] and errs == []
    assert [r["claim_id"] for r in rejected] == ["CLM-LOOP-DENT-1", "CLM-LOOP-VIS-2"]

    # 6. Parse-errored X12-loop JSON preserves loop_2300.claim_id and loop_2300.clm_01
    bad_loop_ids = tmp_path / "bad_loop_ids.json"
    bad_loop_ids.write_text(json.dumps([
        {
            "claim_type": "PROFESSIONAL",
            "line_of_business": "INVALID_LOB",
            "loop_2300": {"claim_id": "CLM-ERR-LOOP-1", "total_charge_amount": 100.0},
            "loop_2400": [],
        },
        {
            "claim_type": "PROFESSIONAL",
            "line_of_business": "INVALID_LOB",
            "loop_2300": {"clm_01": "CLM-ERR-LOOP-2", "clm_02": 100.0},
            "loop_2400": [],
        },
        {
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "loop_2300": "not-a-dict",
        },
    ]), encoding="utf-8")
    err_recs = list(loader.iter_claims_file(str(bad_loop_ids)))
    assert [r.claim_id for r in err_recs] == ["CLM-ERR-LOOP-1", "CLM-ERR-LOOP-2", "INDEX-2"]
    assert all(r.parse_error is not None for r in err_recs)
    assert "CLM-ERR-LOOP-1" in err_recs[0].parse_error
    assert "CLM-ERR-LOOP-2" in err_recs[1].parse_error


def test_x12_envelope_isolation_across_st_se_and_nm1_loops(tmp_path: Path):
    loader = X12ClaimLoader()

    # Transaction 1 sets Dental/Medicaid/NPI/Member/FilingDate; Transaction 2 omits them -> must NOT bleed.
    # Transaction 3 tests intra-transaction NM1*IL LOB reset back to payer_lob and empty NM1*41/NM1*IL reset.
    multi_tx = tmp_path / "multi_tx.x12"
    multi_tx.write_text(
        # Tx 1: Facility + Medicare payer + Medicaid subscriber + specific NPI + filing date
        "ST*837*0001*005010X223A2~"
        "BHT*0019*00*TX1*20250101*1200*CH~"
        "NM1*41*2*HOSPITAL A*****XX*1548291034~"
        "NM1*40*2*PRICING HUB MEDICARE*****46*PAYER1~"
        "NM1*IL*1*DOE*ONE****MI*MEDICAID-001~"
        "CLM*CLM-TX1*500.00~"
        "SV2*0110*HC:0001*500.00*UN*1~"
        "SE*8*0001~"
        # Tx 2: Minimal transaction omitting BHT, NM1*41, NM1*40, NM1*IL, and ST version
        "ST*837*0002~"
        "CLM*CLM-TX2*200.00~"
        "SV1*HC:99214*200.00*UN*1***1~"
        "SE*4*0002~"
        # Tx 3: Intra-transaction NM1*IL LOB bleed + empty NM1*41 / NM1*IL resets
        "ST*837*0003*005010X222A1~"
        "BHT*0019*00*TX3*20260120*1200*CH~"
        "NM1*41*2*CLINIC A*****XX*1982730192~"
        "NM1*40*2*PRICING HUB MEDICARE*****46*PAYER2~"
        "NM1*IL*1*SUB*MCD****MI*MEDICAID-071~"
        "CLM*CLM-TX3-A*120.00~"
        "SV1*HC:99213*120.00*UN*1***1~"
        "NM1*IL*1*SUB*MED****MI*SUB-999~"
        "CLM*CLM-TX3-B*130.00~"
        "SV1*HC:99213*130.00*UN*1***1~"
        "NM1*41*2*BAD CLINIC~"
        "NM1*IL*1*ANON*SUB~"
        "CLM*CLM-TX3-C*140.00~"
        "SV1*HC:99213*140.00*UN*1***1~"
        "SE*15*0003~",
        encoding="utf-8",
    )
    claims, rejected, errs = loader.load_claims_file(str(multi_tx))
    assert errs == [] and rejected == []
    by_id = {c.claim_id: c for c in claims}
    assert list(by_id) == ["CLM-TX1", "CLM-TX2", "CLM-TX3-A", "CLM-TX3-B", "CLM-TX3-C"]

    tx1 = by_id["CLM-TX1"]
    assert tx1.claim_type == ClaimType.FACILITY
    assert tx1.line_of_business == LineOfBusiness.MEDICAID
    assert tx1.billing_provider_npi == "1548291034"
    assert tx1.member_id == "MEDICAID-001"
    assert tx1.filing_date == "2025-01-01"

    # Tx 2 must reset to defaults (fail-closed NPI, default member/LOB/type/filing_date)
    tx2 = by_id["CLM-TX2"]
    assert tx2.claim_type == ClaimType.PROFESSIONAL
    assert tx2.line_of_business == LineOfBusiness.COMMERCIAL
    assert tx2.billing_provider_npi == "0000000000"
    assert tx2.rendering_provider_npi == "0000000000"
    assert tx2.member_id == "MEM-UNKNOWN"
    assert tx2.filing_date == "2026-02-01"

    # Tx 3A inherits Medicaid from subscriber ID; Tx 3B resets to payer_lob (MEDICARE)
    assert by_id["CLM-TX3-A"].line_of_business == LineOfBusiness.MEDICAID
    assert by_id["CLM-TX3-B"].line_of_business == LineOfBusiness.MEDICARE
    assert by_id["CLM-TX3-B"].member_id == "SUB-999"

    # Tx 3C has empty NM1*41 and NM1*IL element 9 -> fails closed to sentinel values
    tx3c = by_id["CLM-TX3-C"]
    assert tx3c.billing_provider_npi == "0000000000"
    assert tx3c.rendering_provider_npi == "0000000000"
    assert tx3c.member_id == "MEM-UNKNOWN"
    assert tx3c.line_of_business == LineOfBusiness.MEDICARE


def test_claim_models_and_loader_reject_negative_amounts_and_units(tmp_path: Path):
    with pytest.raises(ValueError, match="non-negative"):
        ClaimLine(line_number=1, procedure_code="99214", billed_amount=-10.0)
    with pytest.raises(ValueError, match="non-negative"):
        ClaimLine(line_number=1, procedure_code="99214", billed_amount=10.0, units=-1.0)
    with pytest.raises(ValueError, match="non-negative"):
        Claim(
            claim_id="CLM-NEG-TOTAL",
            claim_type=ClaimType.PROFESSIONAL,
            line_of_business=LineOfBusiness.COMMERCIAL,
            member_id="MEM-1",
            billing_provider_npi="1982730192",
            rendering_provider_npi="1982730192",
            principal_diagnosis="I10",
            lines=[ClaimLine(line_number=1, procedure_code="99214", billed_amount=100.0)],
            total_billed_amount=-100.0,
        )

    loader = X12ClaimLoader()
    neg_json = tmp_path / "neg_claims.json"
    neg_json.write_text(json.dumps([
        {
            "claim_id": "CLM-NEG-LINE",
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "member_id": "MEM-1",
            "billing_provider_npi": "1982730192",
            "rendering_provider_npi": "1982730192",
            "principal_diagnosis": "I10",
            "total_billed_amount": 100.0,
            "lines": [{"line_number": 1, "procedure_code": "99214", "billed_amount": -50.0, "units": 1.0}],
        },
        {
            "claim_id": "CLM-NEG-UNITS",
            "claim_type": "PROFESSIONAL",
            "line_of_business": "COMMERCIAL",
            "member_id": "MEM-1",
            "billing_provider_npi": "1982730192",
            "rendering_provider_npi": "1982730192",
            "principal_diagnosis": "I10",
            "total_billed_amount": 100.0,
            "lines": [{"line_number": 1, "procedure_code": "99214", "billed_amount": 100.0, "units": -2.0}],
        },
    ]), encoding="utf-8")
    claims, rejected, errs = loader.load_claims_file(str(neg_json))
    assert claims == [] and rejected == []
    assert len(errs) == 2
    assert "CLM-NEG-LINE" in errs[0] and "non-negative" in errs[0]
    assert "CLM-NEG-UNITS" in errs[1] and "non-negative" in errs[1]

    neg_x12 = tmp_path / "neg_claim.x12"
    neg_x12.write_text(
        "ST*837*0001*005010X222A1~CLM*CLM-X12-NEG*-250.00~SV1*HC:99214*-250.00*UN*1***1~SE*3*0001~",
        encoding="utf-8",
    )
    claims_x, rejected_x, errs_x = loader.load_claims_file(str(neg_x12))
    assert claims_x == [] and rejected_x == []
    assert len(errs_x) == 1 and "Failed to parse raw X12 file:" in errs_x[0]


def test_missing_pdf_and_list_directory_files_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Missing PDF files return explicit "not found" errors in ContractParser and PolicyParser
    missing_pdf = str(tmp_path / "missing_doc.pdf")
    cp = ContractParser()
    for card, errs in (cp.parse_file(missing_pdf), cp.parse_pdf_contract(missing_pdf)):
        assert card is None
        assert len(errs) == 1 and "Contract file not found:" in errs[0]

    pp = PolicyParser()
    for rules, errs in (pp.parse_file(missing_pdf), pp.parse_pdf_policy(missing_pdf)):
        assert rules == []
        assert len(errs) == 1 and "Policy file not found:" in errs[0]

    # 2. list_directory_files handles NUL bytes, regular files, PermissionError on iterdir, and OSError on is_file
    files, err = list_directory_files(str(tmp_path / "bad\x00dir"))
    assert files == [] and err is not None and "Cannot read directory" in err

    regular_file = tmp_path / "not_a_dir.json"
    regular_file.write_text("{}", encoding="utf-8")
    files, err = list_directory_files(regular_file)
    assert files == [] and err is not None and "Directory does not exist:" in err

    def _raise_perm(self):
        raise PermissionError("permission denied")

    monkeypatch.setattr(Path, "iterdir", _raise_perm)
    files, err = list_directory_files(tmp_path)
    assert files == [] and err is not None and "Cannot read directory" in err
    assert "dir" in cp.load_directory(str(tmp_path))["errors"]
    assert "dir" in pp.load_directory(str(tmp_path))["errors"]

    # Unreadable sibling entry during is_file() is skipped cleanly without crashing
    good_file = tmp_path / "ok.json"
    good_file.write_text("{}", encoding="utf-8")
    bad_entry = tmp_path / "unreadable_entry"
    monkeypatch.setattr(Path, "iterdir", lambda self: iter([bad_entry, good_file]))
    orig_is_file = Path.is_file

    def _flaky_is_file(self):
        if self == bad_entry:
            raise PermissionError("cannot stat entry")
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _flaky_is_file)
    files, err = list_directory_files(tmp_path)
    assert err is None and files == [good_file]

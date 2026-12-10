"""Tests for Dashboard Generator Security, Dashboard JS Parity, launch_ui.py, and CLI Scripts."""

import hashlib
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
import pytest

from src.config import load_config
from src.ui.dashboard_generator import generate_dashboard, DASHBOARD_PATH


def test_dashboard_generator_escapes_xss_backrefs_multiline_and_preserves_template(tmp_path: Path):
    template_before = hashlib.sha256(Path(DASHBOARD_PATH).read_bytes()).hexdigest()

    # 1. Stored XSS payload must be HTML-escaped
    xss_out = tmp_path / "xss.html"
    generate_dashboard(
        query_title='<img src=x onerror=alert(1)>',
        custom_notes='<script>alert("note")</script>',
        results={"total_claims": 10, "passed_claims": 10, "failed_claims": 0, "concordance_rate": 100.0},
        output_path=str(xss_out),
    )
    xss_html = xss_out.read_text(encoding="utf-8")
    assert "<img src=x onerror=alert(1)>" not in xss_html
    assert "&lt;img src=x onerror=alert(1)&gt;" in xss_html
    assert '<script>alert("note")</script>' not in xss_html
    assert "&lt;script&gt;alert(&quot;note&quot;)&lt;/script&gt;" in xss_html
    assert "Claims: 10/10 passed (100.0% concordance, 0 failed)" in xss_html

    # 2. Backreference sequences (\1, \g<0>) must not crash re.sub
    backref_out = tmp_path / "backref.html"
    generate_dashboard(query_title=r"Analyze C:\1\test \g<0>", output_path=str(backref_out))
    assert r"Analyze C:\1\test \g&lt;0&gt;" in backref_out.read_text(encoding="utf-8")

    # 3. Multiline title + subsequent run must both succeed cleanly
    multi_out = tmp_path / "multi.html"
    generate_dashboard(query_title="Line1\nLine2", output_path=str(multi_out))
    assert "Line1\nLine2" in multi_out.read_text(encoding="utf-8")

    # 4. Verification task with JSON claims file must route to tab-verification (not tab-ingestion)
    verif_out = tmp_path / "verif.html"
    generate_dashboard(
        task_type="verification",
        claims_file="data/claims_x12/sample_parsed_x12_loops.json",
        output_path=str(verif_out),
    )
    verif_html = verif_out.read_text(encoding="utf-8")
    assert '<div id="tab-verification" class="tab-panel active"' in verif_html

    # 5. Source template src/ui/dashboard.html must NEVER be mutated
    template_after = hashlib.sha256(Path(DASHBOARD_PATH).read_bytes()).hexdigest()
    assert template_after == template_before


def test_dashboard_html_static_parity_and_node_xss_checks(repo_root: Path):
    html_text = (repo_root / "src" / "ui" / "dashboard.html").read_text(encoding="utf-8")

    # Fabricated golden claims removed; real golden claims present
    assert "CLM-MED-FAC-031" not in html_text
    assert "CLM-MCD-PROF-071" not in html_text
    assert "CLM-MED-FAC-066" in html_text
    assert "CLM-MCD-PROF-081" in html_text
    # Policy table CPTs match data/policies/cms_lcd_ncd_policies.json
    assert "93000, 93000-26, 93000-TC" in html_text
    assert "93306, 93307, 93308" not in html_text

    if shutil.which("node") is None:
        pytest.skip("node not installed")

    js_probe = r"""
const fs = require("fs");
const vm = require("vm");
const html = fs.readFileSync(process.argv[1], "utf8");
const m = html.match(/<script>([\s\S]*?)<\/script>/);
if (!m) throw new Error("No script block found");
const elements = {};
const mk = (id) => ({ id, value: "", innerText: "", textContent: "", innerHTML: "", style: {}, className: "", classList: { add(){}, remove(){} }, getAttribute(){ return ""; }, scrollIntoView(){} });
const ctx = {
  document: {
    body: { getAttribute(){ return "light"; }, setAttribute(){} },
    getElementById(id){ return elements[id] || (elements[id] = mk(id)); },
    querySelectorAll(){ return []; }
  },
  window: { location: { search: "", hash: "" }, isSecureContext: false },
  URLSearchParams, localStorage: { getItem(){ return null; }, setItem(){} },
  navigator: {}, setTimeout: () => {}, console
};
elements.simLob = mk("simLob"); elements.simLob.value = "COMMERCIAL";
elements.simCpt = mk("simCpt"); elements.simCpt.value = "99214";
elements.simModifier = mk("simModifier"); elements.simModifier.value = "";
elements.simBilled = mk("simBilled"); elements.simBilled.value = "350";
elements.simFiling = mk("simFiling"); elements.simFiling.value = "TIMELY";
vm.createContext(ctx);
vm.runInContext(m[1], ctx);

// DOM XSS check
elements.rawX12Input.value = "ST*837*0001*005010X222A1~BHT*0019*00*X*20260201*1200*CH~NM1*41*2*C*****XX*<svg onload=alert(1)>~NM1*IL*1*M*1****MI*MEM-COMM-001~CLM*<img src=x onerror=alert(1)>*250~SV1*HC:99214*250*UN*1***1~DTP*472*D8*20260115~";
ctx.adjudicateCurrentClaim(false);
const xssHtml = elements.claimEvalPanel.innerHTML;
if (xssHtml.includes("<img src=x") || xssHtml.includes("<svg onload=")) throw new Error("DOM XSS unescaped");

// CLM-COMM-PROF-006 parity ($2,115.00)
ctx.loadClaimItem("CLM-COMM-PROF-006", false);
if (!elements.claimEvalPanel.innerHTML.includes("$2,115.00")) throw new Error("CLM-COMM-PROF-006 mismatch");

// CLM-MED-FAC-066 Medicare DRG 470 parity ($14,040.00 = 7200 * 1.95)
ctx.loadClaimItem("CLM-MED-FAC-066", false);
if (!elements.claimEvalPanel.innerHTML.includes("$14,040.00")) throw new Error("CLM-MED-FAC-066 mismatch");

// High-dollar Medicaid DRG 871 -> SUSPENDED ($0.00)
elements.rawX12Input.value = "ST*837*0001*005010X223A2~BHT*0019*00*M*20260201*1200*CH~NM1*40*2*PRICING HUB MEDICAID*****46*P~NM1*IL*1*M*1****MI*MEDICAID-071~CLM*CLM-HD*125000~HI*BK:I2109*DR:871~SV2*0200*HC:0001*125000*UN*10~DTP*472*D8*20260115~";
ctx.adjudicateCurrentClaim(false);
if (!elements.claimEvalPanel.innerHTML.includes("SUSPENDED") || !elements.claimEvalPanel.innerHTML.includes("$0.00")) throw new Error("Medicaid HD mismatch");

// Uncontracted CPT 99999 fails closed (DENIED CO-16)
elements.rawX12Input.value = "ST*837*0001*005010X222A1~BHT*0019*00*U*20260201*1200*CH~NM1*IL*1*M*1****MI*MEM-COMM-001~CLM*CLM-UNK*250~SV1*HC:99999*250*UN*1***1~DTP*472*D8*20260115~";
ctx.adjudicateCurrentClaim(false);
if (!elements.claimEvalPanel.innerHTML.includes("DENIED (CO-16)") || elements.claimEvalPanel.innerHTML.includes("$165.00")) throw new Error("Uncontracted CPT failed open");

// Tab 2 simulator parity: 71046 -26 Commercial ($35), Medicare ($28); 99214 -51 ($165)
elements.simLob.value = "COMMERCIAL"; elements.simCpt.value = "71046"; elements.simModifier.value = "26"; elements.simFiling.value = "TIMELY";
ctx.runSimulation();
if (!elements.simResult.innerHTML.includes("$35.00")) throw new Error("Tab 2 Commercial 71046-26 mismatch");
elements.simLob.value = "MEDICARE"; ctx.runSimulation();
if (!elements.simResult.innerHTML.includes("$28.00")) throw new Error("Tab 2 Medicare 71046-26 mismatch");
elements.simLob.value = "COMMERCIAL"; elements.simCpt.value = "99214"; elements.simModifier.value = "51"; ctx.runSimulation();
if (!elements.simResult.innerHTML.includes("$165.00")) throw new Error("Tab 2 99214-51 mismatch");
"""
    proc = subprocess.run(
        ["node", "-e", js_probe, str(repo_root / "src" / "ui" / "dashboard.html")],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Dashboard JS parity/XSS failed: {proc.stderr}"


def test_launch_ui_restricts_static_serving_to_dashboard_only(tmp_path: Path):
    import scripts.launch_ui as launch_ui

    serve_dir = tmp_path / "output"
    serve_dir.mkdir()
    (serve_dir / "dashboard.html").write_text("<html><body>OK</body></html>", encoding="utf-8")
    (serve_dir / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")

    server, port = launch_ui.create_dashboard_server(serve_dir=str(serve_dir), start_port=18080)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Allowed paths return 200
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/dashboard.html?tab=verification") as resp:
            assert resp.status == 200
            assert b"OK" in resp.read()

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
            assert resp.status == 200
            assert b"OK" in resp.read()

        # Disallowed paths (.git, sibling files, traversal) must return 404
        for blocked in ("/.git/HEAD", "/secret.txt", "/scripts/launch_ui.py", "/../configs/pricing_hub_config.yaml"):
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{blocked}")
            assert exc_info.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_cli_scripts_fail_closed_and_support_no_sample_audit(repo_root: Path, tmp_path: Path):
    # 1. run_ingestion.py exits non-zero on missing contracts dir
    proc_ing = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "run_ingestion.py"), "--contracts-dir", str(tmp_path / "missing")],
        capture_output=True,
        text=True,
    )
    assert proc_ing.returncode != 0
    assert "INGESTION STATUS: FAILED" in proc_ing.stdout

    # 2. run_verification.py exits non-zero on missing contracts dir
    proc_ver_missing = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "run_verification.py"),
            "--contracts-dir",
            str(tmp_path / "missing"),
            "--no-sample-audit",
        ],
        capture_output=True,
        text=True,
    )
    assert proc_ver_missing.returncode != 0

    # 3. run_verification.py exits non-zero on dental excluded claim
    proc_dental = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "run_verification.py"),
            "--claims-file",
            str(repo_root / "data" / "claims_x12" / "sample_837d_dental_excluded.x12"),
            "--no-sample-audit",
            "--dashboard-output",
            str(tmp_path / "dental_dash.html"),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_dental.returncode != 0
    assert "SAMPLE AUDIT TRAIL" not in proc_dental.stdout

    # 4. run_verification.py on raw X12 without ground truth does NOT falsely print 100% parity
    proc_x12 = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "run_verification.py"),
            "--claims-file",
            str(repo_root / "data" / "claims_x12" / "sample_837p_professional.x12"),
            "--no-sample-audit",
            "--dashboard-output",
            str(tmp_path / "x12_dash.html"),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_x12.returncode == 0
    assert "100% GROUND TRUTH PARITY ACHIEVED" not in proc_x12.stdout
    assert "ADJUDICATED WITHOUT GROUND TRUTH" in proc_x12.stdout


def test_pricing_hub_config_yaml_loaded():
    cfg = load_config()
    assert cfg["sla_thresholds"]["stalled_sla_limit_seconds"] == 14400
    assert cfg["sla_thresholds"]["outstanding_warning_seconds"] == 7200
    assert cfg["sla_thresholds"]["max_variance_tolerance"] == 0.0001
    assert cfg["sla_thresholds"]["batch_failure_alert_rate"] == 0.02

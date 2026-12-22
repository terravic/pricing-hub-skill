"""Tests for Dashboard Generator Security, Dashboard JS Parity, launch_ui.py, and CLI Scripts."""

import hashlib
from html.parser import HTMLParser
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
import pytest

from src.config import coerce_finite_number, get_sla_threshold, is_finite_number, load_config
from src.ui.dashboard_generator import generate_dashboard, DASHBOARD_PATH

_NODE_DASHBOARD_ENV_JS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function createDashboardEnv(htmlPath, { saved = null, prefersDark = false, throwStorage = false, withMatchMedia = true } = {}) {
  const html = fs.readFileSync(htmlPath, "utf8");
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((x) => x[1]);
  assert.ok(scripts.length >= 2, "Expected anti-FOUC head script + main script");

  const store = {};
  if (saved !== null) store.pricing_hub_theme = saved;
  const rootAttrs = {};
  const elements = {};

  const mkBtn = (id, mode) => {
    const attrs = { "data-theme": mode, "aria-pressed": "false" };
    const classes = new Set();
    const listeners = {};
    return {
      id,
      classList: {
        add(c) { classes.add(c); },
        remove(c) { classes.delete(c); },
        toggle(c, force) {
          const shouldAdd = force === undefined ? !classes.has(c) : Boolean(force);
          if (shouldAdd) classes.add(c);
          else classes.delete(c);
        },
        contains(c) { return classes.has(c); }
      },
      getAttribute(k) { return attrs[k] ?? ""; },
      setAttribute(k, v) { attrs[k] = String(v); },
      addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
      click() { (listeners.click || []).forEach(fn => fn()); }
    };
  };

  const themeBtns = [
    mkBtn("themeBtnLight", "light"),
    mkBtn("themeBtnDark", "dark"),
    mkBtn("themeBtnSystem", "system"),
  ];

  const mk = (id) => ({
    id, value: "", innerText: "", textContent: "", innerHTML: "",
    style: {}, className: "",
    classList: { add() {}, remove() {}, toggle() {} },
    getAttribute() { return ""; },
    setAttribute() {},
    addEventListener() {},
    scrollIntoView() {}
  });

  const mqlListeners = [];
  const mql = {
    matches: prefersDark,
    addEventListener(ev, fn) { if (ev === "change") mqlListeners.push(fn); }
  };

  const win = { location: { search: "", hash: "" }, isSecureContext: false };
  if (withMatchMedia) win.matchMedia = () => mql;

  const ctx = {
    document: {
      documentElement: {
        getAttribute(k) { return rootAttrs[k] || null; },
        setAttribute(k, v) { rootAttrs[k] = String(v); }
      },
      getElementById(id) { return elements[id] || (elements[id] = mk(id)); },
      querySelectorAll(sel) { return sel.includes("theme-selector-btn") ? themeBtns : []; }
    },
    window: win,
    URLSearchParams,
    localStorage: {
      getItem(k) {
        if (throwStorage) throw new Error("blocked");
        return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null;
      },
      setItem(k, v) {
        if (throwStorage) throw new Error("blocked");
        store[k] = String(v);
      }
    },
    navigator: {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    console
  };

  const simDefaults = {
    simLob: "COMMERCIAL",
    simCpt: "99214",
    simModifier: "",
    simBilled: "350",
    simFiling: "TIMELY",
  };
  for (const [id, val] of Object.entries(simDefaults)) {
    elements[id] = mk(id);
    elements[id].value = val;
  }

  vm.createContext(ctx);
  vm.runInContext(scripts[0], ctx);
  const foucTheme = rootAttrs["data-theme"];
  for (const code of scripts.slice(1)) vm.runInContext(code, ctx);

  return {
    ctx,
    elements,
    foucTheme,
    rootAttrs,
    store,
    themeBtns,
    emitSystemChange(dark) {
      mql.matches = dark;
      mqlListeners.forEach(fn => fn({ matches: dark }));
    }
  };
}
"""


def _run_dashboard_node_probe(html_path: Path, probe_body: str, label: str) -> None:
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    proc = subprocess.run(
        ["node", "-e", _NODE_DASHBOARD_ENV_JS + "\n" + probe_body, str(html_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"{label} failed: {proc.stderr}"


class _ThemeSelectorParser(HTMLParser):
    """Extracts #themeSelector attributes and its child buttons without relying on attribute order."""

    def __init__(self):
        super().__init__()
        self.selector_attrs = None
        self.buttons = []
        self._selector_depth = 0
        self._active_btn = None

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if self._selector_depth == 0:
            if tag == "div" and attr_map.get("id") == "themeSelector":
                self.selector_attrs = attr_map
                self._selector_depth = 1
            return

        if tag == "div":
            self._selector_depth += 1
        elif tag == "button" and self._active_btn is None:
            self._active_btn = {"attrs": attr_map, "has_svg": False, "text_parts": []}
        elif tag == "svg" and self._active_btn is not None:
            self._active_btn["has_svg"] = True

    def handle_endtag(self, tag):
        if self._selector_depth == 0:
            return
        if tag == "button" and self._active_btn is not None:
            self._active_btn["visible_text"] = "".join(self._active_btn["text_parts"]).strip()
            self.buttons.append(self._active_btn)
            self._active_btn = None
        elif tag == "div":
            self._selector_depth -= 1

    def handle_data(self, data):
        if self._active_btn is not None:
            self._active_btn["text_parts"].append(data)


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

    # 5. Explicit empty output_path fails closed instead of overwriting default output/dashboard.html
    with pytest.raises(ValueError):
        generate_dashboard(output_path="")

    # 6. Source template src/ui/dashboard.html must NEVER be mutated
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
    # Accessibility attributes on Tab 2 labels, Tab 3 filter, and Tab 5 cog nodes
    assert '<label for="simLob">' in html_text
    assert 'id="filterLob" aria-label=' in html_text
    assert 'id="node-member" role="button" tabindex="0"' in html_text

    js_probe = r"""
const { ctx, elements } = createDashboardEnv(process.argv[1], { withMatchMedia: false });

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

// Out-of-window >$100k facility claim must DENY CO-16 (matching PricingRouter), NOT SUSPEND
elements.rawX12Input.value = "ST*837*0001*005010X223A2~BHT*0019*00*OOW*20240201*1200*CH~NM1*40*2*PRICING HUB COMMERCIAL*****46*P~NM1*IL*1*M*1****MI*MEM-COMM-001~CLM*CLM-OOW-HD*125000~HI*BK:I2109*DR:871~SV2*0200*HC:0001*125000*UN*10~DTP*472*D8*20240115~";
ctx.adjudicateCurrentClaim(false);
if (!elements.claimEvalPanel.innerHTML.includes("DENIED (CO-16)") || elements.claimEvalPanel.innerHTML.includes("SUSPENDED")) throw new Error("Out-of-window >$100k parity mismatch");

// UTF-8 BOM-prefixed raw 837D dental claim still triggers scope exclusion
elements.rawX12Input.value = "\uFEFFST*837*0003*005010X224A2~BHT*0019*00*D*20260115*1200*CH~CLM*CLM-BOM-DENT*85~SV3*AD:D0120*85**1~";
ctx.adjudicateCurrentClaim(false);
if (!elements.claimEvalPanel.innerHTML.includes("REJECT_UNSUPPORTED_LOB_EXCLUSION")) throw new Error("BOM 837D scope rejection failed");

// remediateLoad is idempotent on repeated invocations
ctx.remediateLoad("LOAD-MCD-COMM-03");
ctx.remediateLoad("LOAD-MCD-COMM-03");
if (elements.countLoaded.innerText !== 2 || elements.countStalled.innerText !== 2) throw new Error("remediateLoad not idempotent");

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
    _run_dashboard_node_probe(repo_root / "src" / "ui" / "dashboard.html", js_probe, "Dashboard JS parity/XSS")


def test_launch_ui_restricts_static_serving_to_dashboard_only(tmp_path: Path):
    import scripts.launch_ui as launch_ui

    serve_dir = tmp_path / "output"
    serve_dir.mkdir()
    (serve_dir / "dashboard.html").write_text("<html><body>OK</body></html>", encoding="utf-8")
    (serve_dir / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")

    with pytest.raises(ValueError):
        launch_ui.create_dashboard_server(serve_dir=str(serve_dir), start_port=-1)

    server, port = launch_ui.create_dashboard_server(serve_dir=str(serve_dir), start_port=0)
    assert port > 0
    assert server.allow_reuse_address is (os.name != "nt")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Allowed paths return 200 (isolated from ambient HTTP_PROXY/http_proxy env vars)
        with opener.open(f"http://127.0.0.1:{port}/dashboard.html?tab=verification", timeout=5) as resp:
            assert resp.status == 200
            assert b"OK" in resp.read()

        with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            assert resp.status == 200
            assert b"OK" in resp.read()

        # Disallowed paths (.git, sibling files, traversal) must return 404
        for blocked in ("/.git/HEAD", "/secret.txt", "/scripts/launch_ui.py", "/../configs/pricing_hub_config.yaml"):
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                opener.open(f"http://127.0.0.1:{port}{blocked}", timeout=5)
            assert exc_info.value.code == 404
            exc_info.value.close()
    finally:
        server.shutdown()
        server.server_close()


def test_cli_scripts_fail_closed_and_support_no_sample_audit(repo_root: Path, tmp_path: Path):
    # 1. run_ingestion.py exits non-zero on missing contracts dir
    proc_ing = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "run_ingestion.py"), "--contracts-dir", str(tmp_path / "missing")],
        capture_output=True,
        text=True,
        timeout=30,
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
        timeout=30,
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
        timeout=30,
    )
    assert proc_dental.returncode != 0
    assert "SAMPLE AUDIT TRAIL" not in proc_dental.stdout

    # 4. run_verification.py on raw X12 without ground truth does NOT falsely print 100% parity
    custom_x12_dash = tmp_path / "x12_dash.html"
    proc_x12 = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "run_verification.py"),
            "--claims-file",
            str(repo_root / "data" / "claims_x12" / "sample_837p_professional.x12"),
            "--no-sample-audit",
            "--dashboard-output",
            str(custom_x12_dash),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_x12.returncode == 0
    assert "100% GROUND TRUTH PARITY ACHIEVED" not in proc_x12.stdout
    assert "ADJUDICATED WITHOUT GROUND TRUTH" in proc_x12.stdout
    assert str(custom_x12_dash) in proc_x12.stdout


def test_pricing_hub_config_yaml_loaded_and_fails_closed(tmp_path: Path):
    cfg = load_config()
    assert cfg["sla_thresholds"]["stalled_sla_limit_seconds"] == 14400
    assert cfg["sla_thresholds"]["outstanding_warning_seconds"] == 7200
    assert cfg["sla_thresholds"]["max_variance_tolerance"] == 0.0001
    assert cfg["sla_thresholds"]["batch_failure_alert_rate"] == 0.02

    # Explicit empty config_path fails closed
    with pytest.raises(ValueError):
        load_config("")

    # UTF-8 BOM YAML config loads cleanly and cache invalidates on file change
    bom_cfg = tmp_path / "cfg.yaml"
    bom_cfg.write_bytes("\ufeffsla_thresholds:\n  stalled_sla_limit_seconds: 3600\n".encode("utf-8"))
    assert load_config(str(bom_cfg))["sla_thresholds"]["stalled_sla_limit_seconds"] == 3600
    bom_cfg.write_text("sla_thresholds:\n  stalled_sla_limit_seconds: 18000\n", encoding="utf-8")
    assert load_config(str(bom_cfg))["sla_thresholds"]["stalled_sla_limit_seconds"] == 18000

    # Non-finite, negative, oversized-int, or bool SLA overrides fail closed (float & int defaults)
    assert is_finite_number(42) is True
    assert is_finite_number(3.14) is True
    assert is_finite_number(10**400) is False
    assert is_finite_number(-10**400) is False
    assert is_finite_number(True) is False
    assert get_sla_threshold("stalled_sla_limit_seconds", 14400, 3600) == 3600

    for bad_override in (float("nan"), float("inf"), -0.01, True, 10**400):
        with pytest.raises(ValueError):
            get_sla_threshold("allowable_tolerance_dollars", 0.01, bad_override)

    for bad_int_override in (float("nan"), float("inf"), -1, -0.5, 0.9, 3600.9, -1.0, True, 10**400, -(10**400)):
        with pytest.raises(ValueError):
            get_sla_threshold("stalled_sla_limit_seconds", 14400, bad_int_override)

    # Integral float coerces cleanly to int; fractional floats fail closed
    assert get_sla_threshold("stalled_sla_limit_seconds", 14400, 3600.0) == 3600
    assert type(get_sla_threshold("stalled_sla_limit_seconds", 14400, 3600.0)) is int
    with pytest.raises(ValueError):
        coerce_finite_number(-0.5, "frac_int", cast=int)
    with pytest.raises(ValueError):
        coerce_finite_number(0.9, "frac_int", cast=int)
    with pytest.raises(ValueError):
        coerce_finite_number(10**400, "big_int", cast=int)
    with pytest.raises(ValueError):
        coerce_finite_number(10**400, "big_float")


def test_dashboard_theme_selector_icon_only_and_modes(repo_root: Path):
    html_files = [
        repo_root / "src" / "ui" / "dashboard.html",
        repo_root / "output" / "dashboard.html",
        repo_root / "dashboard.html",
    ]

    for html_file in html_files:
        text = html_file.read_text(encoding="utf-8")
        assert ':root[data-theme="dark"]' in text
        assert re.search(r'(?<!:root)\[data-theme="dark"\]', text) is None

        parser = _ThemeSelectorParser()
        parser.feed(text)
        assert parser.selector_attrs is not None, f"Missing #themeSelector in {html_file}"
        assert parser.selector_attrs.get("role") == "group"
        assert parser.selector_attrs.get("aria-label") == "Color theme"
        assert len(parser.buttons) == 3

        seen_modes = []
        for btn in parser.buttons:
            attrs = btn["attrs"]
            assert "onclick" not in attrs
            assert btn["has_svg"] is True
            assert btn["visible_text"] == "", (
                f"Theme button must have zero visible text, got {btn['visible_text']!r}"
            )
            mode = attrs.get("data-theme")
            assert mode in ("light", "dark", "system")
            seen_modes.append(mode)
            assert attrs.get("aria-label")
            assert attrs.get("title")
            assert "aria-pressed" in attrs
        assert seen_modes == ["light", "dark", "system"]

    theme_probe = r"""
const htmlPath = process.argv[1];

// 1. Default 'system' tracks OS dark mode + anti-FOUC + live matchMedia change
const env1 = createDashboardEnv(htmlPath, { saved: null, prefersDark: true });
assert.strictEqual(env1.foucTheme, "dark");
assert.strictEqual(env1.rootAttrs["data-theme"], "dark");
assert.strictEqual(env1.themeBtns[2].getAttribute("aria-pressed"), "true");
assert.strictEqual(env1.themeBtns[2].classList.contains("active"), true);
assert.strictEqual(env1.themeBtns[0].getAttribute("aria-pressed"), "false");
assert.strictEqual(env1.themeBtns[1].getAttribute("aria-pressed"), "false");

env1.emitSystemChange(false);
assert.strictEqual(env1.rootAttrs["data-theme"], "light");

// 2. Clicking Dark persists 'dark' and ignores OS change
env1.themeBtns[1].click();
assert.strictEqual(env1.store.pricing_hub_theme, "dark");
assert.strictEqual(env1.rootAttrs["data-theme"], "dark");
assert.strictEqual(env1.themeBtns[1].getAttribute("aria-pressed"), "true");
assert.strictEqual(env1.themeBtns[2].getAttribute("aria-pressed"), "false");
env1.emitSystemChange(false);
assert.strictEqual(env1.rootAttrs["data-theme"], "dark");

// 3. Clicking Light persists 'light'
env1.themeBtns[0].click();
assert.strictEqual(env1.store.pricing_hub_theme, "light");
assert.strictEqual(env1.rootAttrs["data-theme"], "light");
assert.strictEqual(env1.themeBtns[0].getAttribute("aria-pressed"), "true");
assert.strictEqual(env1.themeBtns[1].getAttribute("aria-pressed"), "false");

// 4. Clicking System returns to live OS tracking
env1.emitSystemChange(true);
assert.strictEqual(env1.rootAttrs["data-theme"], "light");
env1.themeBtns[2].click();
assert.strictEqual(env1.store.pricing_hub_theme, "system");
assert.strictEqual(env1.rootAttrs["data-theme"], "dark");

// 5. Restoring explicit saved 'light' overrides dark OS even in anti-FOUC
const env2 = createDashboardEnv(htmlPath, { saved: "light", prefersDark: true });
assert.strictEqual(env2.foucTheme, "light");
assert.strictEqual(env2.rootAttrs["data-theme"], "light");
assert.strictEqual(env2.themeBtns[0].getAttribute("aria-pressed"), "true");

// 6. Throwing localStorage fails safely without crashing
const env3 = createDashboardEnv(htmlPath, { prefersDark: true, throwStorage: true });
assert.strictEqual(env3.foucTheme, "dark");
assert.strictEqual(env3.rootAttrs["data-theme"], "dark");
env3.themeBtns[0].click();
assert.strictEqual(env3.rootAttrs["data-theme"], "light");
"""
    _run_dashboard_node_probe(repo_root / "src" / "ui" / "dashboard.html", theme_probe, "Theme selector runtime checks")

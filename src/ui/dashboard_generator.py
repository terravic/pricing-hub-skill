"""Dashboard Generator Utility for the Pricing Hub Skill.

Reads the read-only template at src/ui/dashboard.html and writes an adapted interactive
dashboard to output/dashboard.html without mutating the source template in place.
"""

import html
import os
from pathlib import Path
import re
from typing import Optional, Dict, Any, Tuple
from src.config import REPO_ROOT

PROJECT_ROOT = str(REPO_ROOT)
DASHBOARD_PATH = str(REPO_ROOT / "src" / "ui" / "dashboard.html")

_X12_EXTENSIONS = (".x12", ".edi")
_VERIFICATION_KEYWORDS = ("claim", "x12", "edi", "verification", "parity", "audit")
_TASK_ROUTES: Tuple[Tuple[Tuple[str, ...], str, str, str], ...] = (
    (
        ("price", "pricing", "adjudicat", "calculat", "modifier", "split", "fee"),
        "tab-pricing",
        "Task: Claim Pricing & Modifier Adjudication",
        "Adjudication Tested",
    ),
    (
        ("monitor", "bottleneck", "sla", "stalled", "pipeline", "load"),
        "tab-monitoring",
        "Task: Pipeline Migration & Bottleneck Monitoring",
        "Pipeline Tracked",
    ),
    (
        ("cog", "handshake", "inter-cog", "flow", "benefit", "member"),
        "tab-cogs",
        "Task: Multi-Cog Inter-Process Flow",
        "Handshake Verified",
    ),
    (
        _VERIFICATION_KEYWORDS,
        "tab-verification",
        "Task: Claim Ingestion & Verification Parity",
        "Claims Evaluated",
    ),
    (
        ("contract", "policy", "ingest", "ncd", "lcd", "rule"),
        "tab-ingestion",
        "Task: Contract & Policy Ingestion Inspector",
        "Rules Loaded",
    ),
)

_TAB_PANEL_ACTIVE_RE = re.compile(r'<div id="(tab-[a-z0-9]+)" class="tab-panel active"')
_BANNER_TITLE_RE = re.compile(r'<div id="taskBannerTitle"[^>]*>.*?</div>', re.DOTALL)
_BANNER_BADGE_RE = re.compile(r'<span class="badge[^"]*" id="taskBannerBadge">.*?</span>', re.DOTALL)
_BANNER_SUMMARY_RE = re.compile(r'<div id="taskBannerSummary"[^>]*>.*?</div>', re.DOTALL)
_OPTION_SELECTED_RE = re.compile(r'<option value="([0-9a-zA-Z_-]+)" selected>')
_LOAD_CLAIM_ITEM_RE = re.compile(r"loadClaimItem\('[0-9a-zA-Z_-]+', false\);")


def _resolve_dashboard_context(
    file_base: str,
    file_lower: str,
    claims_file: Optional[str],
    task_type: str,
    query_title: Optional[str],
) -> Tuple[str, str, str]:
    """Resolves (target_tab, task_title, badge_text), honoring task_type before generic .json."""
    task_lower = (task_type or "general").lower()
    is_verification_task = any(k in task_lower for k in _VERIFICATION_KEYWORDS)

    if file_lower.endswith(_X12_EXTENSIONS):
        tab, title, badge = "tab-verification", f"Task: Claim .X12 Ingestion • Target: {file_base}", "EDI Evaluated"
    elif "golden" in file_lower:
        tab, title, badge = "tab-verification", f"Task: Batch Parity Verification • Target: {file_base}", "Parity Verified"
    elif claims_file or (file_base and (is_verification_task or "x12" in file_lower or "claim" in file_lower)):
        title = f"Task: Claim Verification • Target: {file_base}" if file_base else "Task: Claim Ingestion & Verification Parity"
        tab, badge = "tab-verification", "Claims Evaluated"
    elif file_lower.endswith((".pdf", ".json", ".yaml", ".yml")):
        if any(k in file_lower for k in ("policy", "ncd", "lcd", "rule")):
            tab, title, badge = "tab-ingestion", f"Task: Clinical Policy Ingestion • Target: {file_base}", "Policy Parsed"
        else:
            tab, title, badge = "tab-ingestion", f"Task: Provider Contract Ingestion • Target: {file_base}", "Contract Parsed"
    else:
        tab, title, badge = next(
            ((t, ttl, bdg) for keywords, t, ttl, bdg in _TASK_ROUTES if any(k in task_lower for k in keywords)),
            ("tab-ingestion", "Task: Pricing Hub Process Inspector", "Analysis Ready"),
        )

    if query_title:
        return tab, query_title, "Inquiry Analyzed"
    return tab, title, badge


def _select_x12_sample(content: str, file_lower: str) -> str:
    if "837i" in file_lower or "facility" in file_lower:
        sample_key = "837i"
    elif "837d" in file_lower or "dental" in file_lower:
        sample_key = "837d"
    else:
        sample_key = "837p"
    content = _OPTION_SELECTED_RE.sub(r'<option value="\1">', content)
    content = content.replace(f'<option value="{sample_key}">', f'<option value="{sample_key}" selected>')
    return _LOAD_CLAIM_ITEM_RE.sub(lambda _: f"loadClaimItem('{sample_key}', false);", content)


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _build_summary_text(
    results: Optional[Dict[str, Any]],
    custom_notes: Optional[str],
) -> str:
    """Formats an optional plain-text summary from execution results and notes."""
    parts = []
    if isinstance(results, dict):
        if "total_claims" in results:
            total = results.get("total_claims", 0)
            passed = results.get("passed_claims", 0)
            failed = results.get("failed_claims", 0)
            rate = results.get("concordance_rate")
            if rate is not None:
                parts.append(f"Claims: {passed}/{total} passed ({rate}% concordance, {failed} failed)")
            else:
                parts.append(f"Claims adjudicated: {total} ({failed} failed)")
        elif "loaded" in results:
            parts.append(
                f"Contracts loaded: {results.get('loaded', 0)}, failed: {results.get('failed', 0)}"
            )
    if custom_notes:
        parts.append(str(custom_notes).strip())
    return " | ".join(p for p in parts if p)


def generate_dashboard(
    results: Optional[Dict[str, Any]] = None,
    task_type: str = "general",
    claims_file: Optional[str] = None,
    input_file: Optional[str] = None,
    query_title: Optional[str] = None,
    custom_notes: Optional[str] = None,
    output_path: Optional[str] = None,
    sync_root: bool = False,
) -> str:
    """Generates output/dashboard.html adapted to the current task or input file.

    Treats src/ui/dashboard.html as a read-only template, escapes all dynamic text
    against HTML/XSS injection, and uses callable regex replacements so backslashes
    and newlines never corrupt the template.
    """
    if not os.path.exists(DASHBOARD_PATH):
        raise FileNotFoundError(f"Dashboard template not found at {DASHBOARD_PATH}")

    with open(DASHBOARD_PATH, "r", encoding="utf-8") as f:
        content = f.read()

    effective_file = os.path.normpath(input_file or claims_file) if (input_file or claims_file) else ""
    file_base = os.path.basename(effective_file) if effective_file else ""
    file_lower = file_base.lower()

    target_tab, task_title, badge_text = _resolve_dashboard_context(
        file_base, file_lower, claims_file, task_type, query_title
    )
    summary_text = _build_summary_text(results, custom_notes)

    content = content.replace('<button class="tab-btn active"', '<button class="tab-btn"')
    content = content.replace(
        f'<button class="tab-btn" onclick="switchTab(\'{target_tab}\')">',
        f'<button class="tab-btn active" onclick="switchTab(\'{target_tab}\')">',
    )

    content = _TAB_PANEL_ACTIVE_RE.sub(r'<div id="\1" class="tab-panel"', content)
    content = content.replace(
        f'<div id="{target_tab}" class="tab-panel"',
        f'<div id="{target_tab}" class="tab-panel active"',
    )

    # Escape dynamic banner content and use callable replacements with re.DOTALL
    safe_title = html.escape(task_title, quote=True)
    safe_badge = html.escape(badge_text, quote=True)
    safe_summary = html.escape(summary_text, quote=True)

    content = _BANNER_TITLE_RE.sub(
        lambda _: f'<div id="taskBannerTitle" style="font-size: 13px; font-weight: 700; color: var(--text-main);">{safe_title}</div>',
        content,
        count=1,
    )
    content = _BANNER_BADGE_RE.sub(
        lambda _: f'<span class="badge badge-success" id="taskBannerBadge">{safe_badge}</span>',
        content,
        count=1,
    )
    content = _BANNER_SUMMARY_RE.sub(
        lambda _: f'<div id="taskBannerSummary" style="font-size: 12px; color: var(--text-muted); margin-top: 2px;">{safe_summary}</div>',
        content,
        count=1,
    )

    if file_lower.endswith(_X12_EXTENSIONS):
        content = _select_x12_sample(content, file_lower)

    # Never overwrite src/ui/dashboard.html; write only to output destination
    if output_path:
        _write_text(Path(output_path), content)
        return output_path

    _write_text(REPO_ROOT / "output" / "dashboard.html", content)
    if sync_root:
        _write_text(REPO_ROOT / "dashboard.html", content)
    return "output/dashboard.html"


def print_dashboard_banner(task_name: str = "Requested Task", claims_file: Optional[str] = None):
    """Prints a standardized banner indicating the dashboard has been adapted and generated as a skill output."""
    view_hint = ""
    if claims_file:
        view_hint = " (Adapted to Tab 3: Verification Parity & Claim Inspector)"

    print("\n" + "=" * 65)
    print(f"[+] SKILL OUTPUT GENERATED FOR: {task_name.upper()}")
    print("=" * 65)
    print(f"[*] Primary Skill Output : output/dashboard.html{view_hint}")
    print("[*] Source UI Template   : src/ui/dashboard.html")
    print("[*] Launch Local Server  : python3 scripts/launch_ui.py")
    print("[*] Copyable URL         : http://localhost:8080/dashboard.html")
    print("=" * 65 + "\n")

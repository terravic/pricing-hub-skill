"""Dashboard Generator Utility for the Pricing Hub Skill.

Reads the read-only template at src/ui/dashboard.html and writes an adapted interactive
dashboard to output/dashboard.html without mutating the source template in place.
"""

import html
import os
import re
from typing import Optional, Dict, Any

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DASHBOARD_PATH = os.path.join(PROJECT_ROOT, "src", "ui", "dashboard.html")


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

    effective_file = input_file or claims_file
    if effective_file:
        effective_file = os.path.normpath(effective_file)

    task_lower = (task_type or "general").lower()
    file_base = os.path.basename(effective_file) if effective_file else ""
    file_lower = file_base.lower()

    is_verification_task = any(
        k in task_lower for k in ("claim", "x12", "edi", "verification", "parity", "audit")
    )

    # Determine target tab and task context dynamically (honor task_type before generic .json)
    target_tab = "tab-ingestion"
    task_title = "Pricing Hub Process Inspector"
    badge_text = "Analysis Ready"

    if effective_file and effective_file.lower().endswith((".x12", ".edi")):
        target_tab = "tab-verification"
        task_title = f"Task: Claim .X12 Ingestion • Target: {file_base}"
        badge_text = "EDI Evaluated"
    elif effective_file and "golden" in file_lower:
        target_tab = "tab-verification"
        task_title = f"Task: Batch Parity Verification • Target: {file_base}"
        badge_text = "Parity Verified"
    elif claims_file or (effective_file and (is_verification_task or "x12" in file_lower or "claim" in file_lower)):
        target_tab = "tab-verification"
        task_title = f"Task: Claim Verification • Target: {file_base}" if file_base else "Task: Claim Ingestion & Verification Parity"
        badge_text = "Claims Evaluated"
    elif effective_file and effective_file.lower().endswith((".pdf", ".json", ".yaml", ".yml")):
        target_tab = "tab-ingestion"
        if any(k in file_lower for k in ("policy", "ncd", "lcd", "rule")):
            task_title = f"Task: Clinical Policy Ingestion • Target: {file_base}"
            badge_text = "Policy Parsed"
        else:
            task_title = f"Task: Provider Contract Ingestion • Target: {file_base}"
            badge_text = "Contract Parsed"
    elif any(k in task_lower for k in ("price", "pricing", "adjudicat", "calculat", "modifier", "split", "fee")):
        target_tab = "tab-pricing"
        task_title = "Task: Claim Pricing & Modifier Adjudication"
        badge_text = "Adjudication Tested"
    elif any(k in task_lower for k in ("monitor", "bottleneck", "sla", "stalled", "pipeline", "load")):
        target_tab = "tab-monitoring"
        task_title = "Task: Pipeline Migration & Bottleneck Monitoring"
        badge_text = "Pipeline Tracked"
    elif any(k in task_lower for k in ("cog", "handshake", "inter-cog", "flow", "benefit", "member")):
        target_tab = "tab-cogs"
        task_title = "Task: Multi-Cog Inter-Process Flow"
        badge_text = "Handshake Verified"
    elif is_verification_task:
        target_tab = "tab-verification"
        task_title = "Task: Claim Ingestion & Verification Parity"
        badge_text = "Claims Evaluated"
    elif any(k in task_lower for k in ("contract", "policy", "ingest", "ncd", "lcd", "rule")):
        target_tab = "tab-ingestion"
        task_title = "Task: Contract & Policy Ingestion Inspector"
        badge_text = "Rules Loaded"
    else:
        target_tab = "tab-ingestion"
        task_title = "Task: Pricing Hub Process Inspector"
        badge_text = "Analysis Ready"

    if query_title:
        task_title = query_title
        badge_text = "Inquiry Analyzed"

    summary_text = _build_summary_text(results, custom_notes)

    # Update active tab buttons
    content = re.sub(r'<button class="tab-btn active"', r'<button class="tab-btn"', content)
    target_btn = f'<button class="tab-btn" onclick="switchTab(\'{target_tab}\')">'
    active_btn = f'<button class="tab-btn active" onclick="switchTab(\'{target_tab}\')">'
    content = content.replace(target_btn, active_btn)

    # Update active tab-panel
    content = re.sub(r'<div id="(tab-[a-z0-9]+)" class="tab-panel active"', r'<div id="\1" class="tab-panel"', content)
    target_panel = f'<div id="{target_tab}" class="tab-panel"'
    active_panel = f'<div id="{target_tab}" class="tab-panel active"'
    content = content.replace(target_panel, active_panel)

    # Escape dynamic banner content and use callable replacements with re.DOTALL
    safe_title = html.escape(task_title, quote=True)
    safe_badge = html.escape(badge_text, quote=True)
    safe_summary = html.escape(summary_text, quote=True)

    content = re.sub(
        r'<div id="taskBannerTitle"[^>]*>.*?</div>',
        lambda _: f'<div id="taskBannerTitle" style="font-size: 13px; font-weight: 700; color: var(--text-main);">{safe_title}</div>',
        content,
        flags=re.DOTALL,
    )
    content = re.sub(
        r'<span class="badge[^"]*" id="taskBannerBadge">.*?</span>',
        lambda _: f'<span class="badge badge-success" id="taskBannerBadge">{safe_badge}</span>',
        content,
        flags=re.DOTALL,
    )
    content = re.sub(
        r'<div id="taskBannerSummary"[^>]*>.*?</div>',
        lambda _: f'<div id="taskBannerSummary" style="font-size: 12px; color: var(--text-muted); margin-top: 2px;">{safe_summary}</div>',
        content,
        flags=re.DOTALL,
    )

    # If an X12 sample was passed, update default select option and load in UI
    if effective_file and effective_file.lower().endswith((".x12", ".edi")):
        sample_key = "837p"
        if "837i" in file_lower or "facility" in file_lower:
            sample_key = "837i"
        elif "837d" in file_lower or "dental" in file_lower:
            sample_key = "837d"
        content = re.sub(r'<option value="([0-9a-zA-Z_-]+)" selected>', r'<option value="\1">', content)
        content = re.sub(
            rf'<option value="{sample_key}">',
            lambda _: f'<option value="{sample_key}" selected>',
            content,
        )
        content = re.sub(
            r"loadClaimItem\('[0-9a-zA-Z_-]+', false\);",
            lambda _: f"loadClaimItem('{sample_key}', false);",
            content,
        )

    # Never overwrite src/ui/dashboard.html; write only to output destination
    if output_path:
        dest = output_path
        parent = os.path.dirname(os.path.abspath(dest))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(content)
        return dest

    output_dir = os.path.join(PROJECT_ROOT, "output")
    os.makedirs(output_dir, exist_ok=True)
    output_dashboard = os.path.join(output_dir, "dashboard.html")
    with open(output_dashboard, "w", encoding="utf-8") as f:
        f.write(content)

    if sync_root:
        root_dashboard = os.path.join(PROJECT_ROOT, "dashboard.html")
        with open(root_dashboard, "w", encoding="utf-8") as f:
            f.write(content)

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

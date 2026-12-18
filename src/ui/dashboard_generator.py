"""Dashboard Generator Utility for the Pricing Hub Skill.

Reads the read-only template at src/ui/dashboard.html and writes an adapted interactive
dashboard to output/dashboard.html without mutating the source template in place.
"""

from functools import lru_cache
import html
import os
from pathlib import Path
import re
import tempfile
from typing import Optional, Dict, Any, Tuple
from src.config import REPO_ROOT

DASHBOARD_PATH = str(REPO_ROOT / "src" / "ui" / "dashboard.html")

_X12_EXTENSIONS = (".x12", ".edi")
_DOC_EXTENSIONS = (".pdf", ".json", ".yaml", ".yml")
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


@lru_cache(maxsize=4)
def _read_template_cached(template_path: str, mtime_ns: int, size: int) -> str:
    return Path(template_path).read_text(encoding="utf-8")


def _load_dashboard_template() -> str:
    template = Path(DASHBOARD_PATH)
    try:
        stat = template.stat()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Dashboard template not found at {DASHBOARD_PATH}") from exc
    return _read_template_cached(DASHBOARD_PATH, stat.st_mtime_ns, stat.st_size)


def _infer_route(
    file_base: str,
    file_lower: str,
    claims_file: Optional[str],
    task_lower: str,
) -> Tuple[str, str, str]:
    is_verification_task = any(k in task_lower for k in _VERIFICATION_KEYWORDS)

    if file_lower.endswith(_X12_EXTENSIONS):
        return "tab-verification", f"Task: Claim .X12 Ingestion • Target: {file_base}", "EDI Evaluated"
    if "golden" in file_lower:
        return "tab-verification", f"Task: Batch Parity Verification • Target: {file_base}", "Parity Verified"
    if claims_file or (file_base and (is_verification_task or "x12" in file_lower or "claim" in file_lower)):
        title = f"Task: Claim Verification • Target: {file_base}" if file_base else "Task: Claim Ingestion & Verification Parity"
        return "tab-verification", title, "Claims Evaluated"
    if file_lower.endswith(_DOC_EXTENSIONS):
        if any(k in file_lower for k in ("policy", "ncd", "lcd", "rule")):
            return "tab-ingestion", f"Task: Clinical Policy Ingestion • Target: {file_base}", "Policy Parsed"
        return "tab-ingestion", f"Task: Provider Contract Ingestion • Target: {file_base}", "Contract Parsed"

    for keywords, tab, title, badge in _TASK_ROUTES:
        if any(k in task_lower for k in keywords):
            return tab, title, badge
    return "tab-ingestion", "Task: Pricing Hub Process Inspector", "Analysis Ready"


def _resolve_dashboard_context(
    file_base: str,
    file_lower: str,
    claims_file: Optional[str],
    task_type: str,
    query_title: Optional[str],
) -> Tuple[str, str, str]:
    """Resolves (target_tab, task_title, badge_text), honoring task_type before generic .json."""
    tab, title, badge = _infer_route(file_base, file_lower, claims_file, (task_type or "general").lower())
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
    content = _OPTION_SELECTED_RE.sub(r'<option value="\1">', content, count=1)
    content = content.replace(f'<option value="{sample_key}">', f'<option value="{sample_key}" selected>', 1)
    return _LOAD_CLAIM_ITEM_RE.sub(lambda _: f"loadClaimItem('{sample_key}', false);", content, count=1)


def _write_text(path: Path, content: str) -> None:
    """Writes UTF-8 text atomically via a same-directory temp file (closed before replace for Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _format_results_summary(results: Optional[Dict[str, Any]]) -> Optional[str]:
    if not isinstance(results, dict):
        return None
    if "total_claims" in results:
        total = results.get("total_claims", 0)
        passed = results.get("passed_claims", 0)
        failed = results.get("failed_claims", 0)
        rate = results.get("concordance_rate")
        if rate is not None:
            return f"Claims: {passed}/{total} passed ({rate}% concordance, {failed} failed)"
        return f"Claims adjudicated: {total} ({failed} failed)"
    if "loaded" in results:
        return f"Contracts loaded: {results.get('loaded', 0)}, failed: {results.get('failed', 0)}"
    return None


def _build_summary_text(
    results: Optional[Dict[str, Any]],
    custom_notes: Optional[str],
) -> str:
    """Formats an optional plain-text summary from execution results and notes."""
    parts = [p for p in (_format_results_summary(results), str(custom_notes).strip() if custom_notes else "") if p]
    return " | ".join(parts)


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
    content = _load_dashboard_template()

    raw_file = input_file or claims_file
    file_base = Path(raw_file).name if raw_file else ""
    file_lower = file_base.lower()

    target_tab, task_title, badge_text = _resolve_dashboard_context(
        file_base, file_lower, claims_file, task_type, query_title
    )
    summary_text = _build_summary_text(results, custom_notes)

    content = content.replace('<button class="tab-btn active"', '<button class="tab-btn"', 1)
    content = content.replace(
        f'<button class="tab-btn" onclick="switchTab(\'{target_tab}\')">',
        f'<button class="tab-btn active" onclick="switchTab(\'{target_tab}\')">',
        1,
    )

    content = _TAB_PANEL_ACTIVE_RE.sub(r'<div id="\1" class="tab-panel"', content, count=1)
    content = content.replace(
        f'<div id="{target_tab}" class="tab-panel"',
        f'<div id="{target_tab}" class="tab-panel active"',
        1,
    )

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

    if output_path is not None:
        if not isinstance(output_path, str) or not output_path.strip():
            raise ValueError("output_path must be a non-empty file path.")
        _write_text(Path(output_path), content)
        return output_path

    _write_text(REPO_ROOT / "output" / "dashboard.html", content)
    if sync_root:
        _write_text(REPO_ROOT / "dashboard.html", content)
    return "output/dashboard.html"


def print_dashboard_banner(
    task_name: str = "Requested Task",
    claims_file: Optional[str] = None,
    output_path: str = "output/dashboard.html",
):
    """Prints a standardized banner indicating the dashboard has been adapted and generated as a skill output."""
    view_hint = ""
    if claims_file:
        view_hint = " (Adapted to Tab 3: Verification Parity & Claim Inspector)"

    print("\n" + "=" * 65)
    print(f"[+] SKILL OUTPUT GENERATED FOR: {task_name.upper()}")
    print("=" * 65)
    print(f"[*] Primary Skill Output : {output_path}{view_hint}")
    print("[*] Source UI Template   : src/ui/dashboard.html")
    print("[*] Launch Local Server  : python3 scripts/launch_ui.py")
    print("[*] Copyable URL         : http://localhost:8080/dashboard.html")
    print("=" * 65 + "\n")

"""Policy and Clinical Guideline Ingestion Parser."""

from pathlib import Path
import re
from typing import Dict, List, Any, Tuple, Optional
from src.ingestion._io import STRUCTURED_EXTENSIONS, load_structured_file, read_pdf_text
from src.models.policy_models import PolicyRule, PolicyType, RuleAction

_REQUIRED_POLICY_FIELDS = (
    "policy_id",
    "policy_title",
    "policy_type",
    "paragraph_id",
    "rule_action",
    "citation_text",
    "rule_description",
)
_NORM_PID_RE = re.compile(r"[^A-Z0-9]+")
_STANDALONE_PID_RE = re.compile(r"\b((?:CMS-(?:NCD|LCD)-[A-Z0-9.]+)|(?:PAYER-RP-\d+))\b")
_STANDALONE_PARA_RE = re.compile(r"(Paragraph\s+[\d.()a-zA-Z]+)")
_STANDALONE_CARC_RE = re.compile(r"\b(CO-\d+)\b")
_CPT_CODE_RE = re.compile(r"\b\d{5}(?:-(?:26|TC))?\b")


def _normalize_policy_id(policy_id: str) -> str:
    return _NORM_PID_RE.sub("_", policy_id.upper()).strip("_")


def _coerce_items(raw: Any) -> List[Any]:
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return raw
    return []


_LIST_POLICY_FIELDS = (
    "target_procedure_codes",
    "required_diagnosis_codes",
    "bundled_exclusive_codes",
    "required_modifiers",
)


def _parse_single_policy_item(idx: int, item: Any) -> Tuple[Optional[PolicyRule], List[str]]:
    if not isinstance(item, dict):
        return None, [f"Item {idx} must be an object, got {type(item).__name__}"]

    missing = [
        f"Item {idx} missing '{k}'"
        for k in _REQUIRED_POLICY_FIELDS
        if k not in item or item[k] in (None, "")
    ]
    if missing:
        return None, missing

    try:
        PolicyType(item["policy_type"])
    except ValueError:
        return None, [f"Item {idx} has invalid policy_type: '{item['policy_type']}'"]

    try:
        RuleAction(item["rule_action"])
    except ValueError:
        return None, [f"Item {idx} has invalid rule_action: '{item['rule_action']}'"]

    field_errors: List[str] = []
    for list_field in _LIST_POLICY_FIELDS:
        if list_field in item:
            val = item[list_field]
            if not isinstance(val, list) or any(not isinstance(elem, str) for elem in val):
                field_errors.append(f"Item {idx} field '{list_field}' must be a list of strings")

    if "timely_filing_limit_days" in item and item["timely_filing_limit_days"] is not None:
        days = item["timely_filing_limit_days"]
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            field_errors.append(f"Item {idx} has invalid timely_filing_limit_days: {days!r}")

    if field_errors:
        return None, field_errors

    try:
        return PolicyRule.from_dict(item), []
    except (KeyError, TypeError, ValueError) as exc:
        return None, [f"Item {idx} failed schema conversion: {exc}"]


class PolicyParser:
    """Parses and indexes CMS LCD/NCD and Commercial Payer Reimbursement Policies."""

    def __init__(self):
        self.policies: Dict[str, PolicyRule] = {}
        self.code_to_policies: Dict[str, List[PolicyRule]] = {}

    def _unregister_rule(self, old_rule: PolicyRule) -> None:
        for code in dict.fromkeys(old_rule.target_procedure_codes):
            entries = self.code_to_policies.get(code)
            if entries is None:
                continue
            remaining = [r for r in entries if r.policy_id != old_rule.policy_id]
            if remaining:
                self.code_to_policies[code] = remaining
            else:
                del self.code_to_policies[code]

    def _register_rule(self, rule: PolicyRule) -> None:
        """Registers a PolicyRule while replacing any prior index entries for the same policy_id."""
        old_rule = self.policies.get(rule.policy_id)
        if old_rule is not None:
            self._unregister_rule(old_rule)

        self.policies[rule.policy_id] = rule
        for code in dict.fromkeys(rule.target_procedure_codes):
            self.code_to_policies.setdefault(code, []).append(rule)

    def _parse_policy_items(self, data: Any) -> Tuple[List[PolicyRule], List[str]]:
        if isinstance(data, dict):
            data = [data]
        elif not isinstance(data, list):
            return [], [f"Policy payload must be a JSON/YAML object or array, got {type(data).__name__}"]

        parsed_rules: List[PolicyRule] = []
        errors: List[str] = []
        for idx, item in enumerate(data):
            rule, item_errors = _parse_single_policy_item(idx, item)
            if rule is None:
                errors.extend(item_errors)
                continue
            self._register_rule(rule)
            parsed_rules.append(rule)

        return parsed_rules, errors

    def _match_loaded_policy(self, pdf_stem: str, full_text: str) -> Optional[PolicyRule]:
        for pid, rule in self.policies.items():
            norm_pid = _normalize_policy_id(pid)
            if pid in full_text or (norm_pid and norm_pid in pdf_stem):
                return rule
        return None

    def _find_companion_policy(self, path: Path, full_text: str) -> Optional[Dict[str, Any]]:
        parent_dir = path.resolve().parent
        pdf_stem = path.stem.upper()
        for entry in sorted(parent_dir.iterdir(), key=lambda p: p.name):
            if entry.suffix.lower() not in STRUCTURED_EXTENSIONS:
                continue
            try:
                raw = load_structured_file(entry)
            except Exception:
                continue
            for item in _coerce_items(raw):
                if not isinstance(item, dict) or not item.get("policy_id"):
                    continue
                pid = str(item["policy_id"])
                norm_pid = _normalize_policy_id(pid)
                if pid in full_text or (norm_pid and norm_pid in pdf_stem):
                    return item
        return None

    def _extract_standalone_pdf_policy(self, path: Path, full_text: str) -> Optional[Dict[str, Any]]:
        pid_match = _STANDALONE_PID_RE.search(full_text)
        para_match = _STANDALONE_PARA_RE.search(full_text)
        if not pid_match or not para_match:
            return None

        policy_id = pid_match.group(1)
        if policy_id.startswith("CMS-NCD"):
            policy_type = PolicyType.CMS_NCD.value
        elif policy_id.startswith("CMS-LCD"):
            policy_type = PolicyType.CMS_LCD.value
        else:
            policy_type = PolicyType.COMMERCIAL_REIMBURSEMENT.value

        carc_match = _STANDALONE_CARC_RE.search(full_text)
        basename = path.name
        first_line = next((ln.strip() for ln in full_text.splitlines() if ln.strip()), policy_id)
        return {
            "policy_id": policy_id,
            "policy_title": first_line,
            "policy_type": policy_type,
            "paragraph_id": para_match.group(1),
            "target_procedure_codes": list(dict.fromkeys(_CPT_CODE_RE.findall(full_text))),
            "rule_action": RuleAction.DENY.value if carc_match else RuleAction.ALLOW.value,
            "citation_text": f"{policy_id}, {para_match.group(1)} ({basename})",
            "rule_description": f"Extracted from standalone PDF {basename}",
            "denial_carc": carc_match.group(1) if carc_match else None,
        }

    def _parse_standalone_pdf(self, path: Path, full_text: str) -> Tuple[List[PolicyRule], List[str]]:
        standalone = self._extract_standalone_pdf_policy(path, full_text)
        if standalone is None:
            return [], [
                f"Standalone policy PDF '{path.name}' lacks structured policy ID/paragraph "
                "and has no matching companion JSON policy."
            ]
        return self._parse_policy_items([standalone])

    def parse_pdf_policy(self, file_path: str) -> Tuple[List[PolicyRule], List[str]]:
        """Extracts policy text from a PDF and matches companion JSON rules or parses standalone metadata."""
        path = Path(file_path)
        try:
            full_text = read_pdf_text(path)
        except Exception as e:
            return [], [f"Failed to read policy PDF: {str(e)}"]

        loaded_match = self._match_loaded_policy(path.stem.upper(), full_text)
        if loaded_match is not None:
            return [loaded_match], []

        companion = self._find_companion_policy(path, full_text)
        if companion is not None:
            return self._parse_policy_items([companion])

        return self._parse_standalone_pdf(path, full_text)

    def parse_file(self, file_path: str) -> Tuple[List[PolicyRule], List[str]]:
        """Parses a policy document JSON, YAML, or PDF file."""
        path = Path(file_path)
        if path.suffix.lower() == ".pdf":
            if not path.exists():
                return [], [f"Policy file not found: {file_path}"]
            return self.parse_pdf_policy(file_path)

        try:
            data = load_structured_file(path)
        except FileNotFoundError:
            return [], [f"Policy file not found: {file_path}"]
        except Exception as e:
            return [], [f"Failed to parse policy file syntax: {str(e)}"]

        return self._parse_policy_items(data)

    def load_directory(self, dir_path: str) -> Dict[str, Any]:
        """Loads and indexes all policy files in a directory."""
        results: Dict[str, Any] = {"loaded_rules": 0, "failed_files": 0, "errors": {}}
        if not isinstance(dir_path, str) or not dir_path.strip():
            results["errors"]["dir"] = [f"Directory does not exist: {dir_path!r}"]
            return results
        directory = Path(dir_path)
        if not directory.is_dir():
            results["errors"]["dir"] = [f"Directory does not exist: {dir_path}"]
            return results

        entries = sorted((p for p in directory.iterdir() if p.is_file()), key=lambda p: p.name)
        structured = [p for p in entries if p.suffix.lower() in STRUCTURED_EXTENSIONS]
        pdfs = [p for p in entries if p.suffix.lower() == ".pdf"]

        for entry in structured:
            rules, errs = self.parse_file(str(entry))
            if errs:
                results["failed_files"] += 1
                results["errors"][entry.name] = errs
            else:
                results["loaded_rules"] += len(rules)

        # Structured files in dir_path are already loaded; skip PDFs matched by stem or body text
        # without re-reading sibling JSON/YAML files or overwriting richer structured rules.
        loaded_policy_ids = tuple(self.policies)
        loaded_norm_ids = [nid for pid in loaded_policy_ids if (nid := _normalize_policy_id(pid))]
        loaded_pid_re = (
            re.compile("|".join(re.escape(pid) for pid in loaded_policy_ids))
            if loaded_policy_ids
            else None
        )
        for entry in pdfs:
            stem = entry.stem.upper()
            if any(nid in stem for nid in loaded_norm_ids):
                continue
            try:
                full_text = read_pdf_text(entry)
            except Exception as e:
                results["failed_files"] += 1
                results["errors"][entry.name] = [f"Failed to read policy PDF: {str(e)}"]
                continue
            if loaded_pid_re is not None and loaded_pid_re.search(full_text):
                continue
            rules, errs = self._parse_standalone_pdf(entry, full_text)
            if errs:
                results["failed_files"] += 1
                results["errors"][entry.name] = errs
            else:
                results["loaded_rules"] += len(rules)

        return results

    def get_policy(self, policy_id: str) -> Optional[PolicyRule]:
        return self.policies.get(policy_id)

    def get_rules_for_procedure(self, procedure_code: str) -> List[PolicyRule]:
        return self.code_to_policies.get(procedure_code, [])

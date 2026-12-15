"""Policy and Clinical Guideline Ingestion Parser."""

import json
import os
import re
from typing import Dict, List, Any, Tuple, Optional
import yaml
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


def _read_pdf_text(file_path: str) -> str:
    import pypdf

    reader = pypdf.PdfReader(file_path)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


class PolicyParser:
    """Parses and indexes CMS LCD/NCD and Commercial Payer Reimbursement Policies."""

    def __init__(self):
        self.policies: Dict[str, PolicyRule] = {}
        self.code_to_policies: Dict[str, List[PolicyRule]] = {}

    def _register_rule(self, rule: PolicyRule) -> None:
        """Registers a PolicyRule while replacing any prior index entries for the same policy_id."""
        old_rule = self.policies.get(rule.policy_id)
        if old_rule is not None:
            for code in dict.fromkeys(old_rule.target_procedure_codes):
                entries = self.code_to_policies.get(code)
                if entries is None:
                    continue
                remaining = [r for r in entries if r.policy_id != rule.policy_id]
                if remaining:
                    self.code_to_policies[code] = remaining
                else:
                    del self.code_to_policies[code]

        self.policies[rule.policy_id] = rule
        for code in dict.fromkeys(rule.target_procedure_codes):
            self.code_to_policies.setdefault(code, []).append(rule)

    def _parse_policy_items(self, data: Any) -> Tuple[List[PolicyRule], List[str]]:
        errors: List[str] = []
        if isinstance(data, dict):
            data = [data]
        elif not isinstance(data, list):
            return [], [f"Policy payload must be a JSON/YAML object or array, got {type(data).__name__}"]

        parsed_rules: List[PolicyRule] = []
        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                errors.append(f"Item {idx} must be an object, got {type(item).__name__}")
                continue

            item_errors = [
                f"Item {idx} missing '{k}'"
                for k in _REQUIRED_POLICY_FIELDS
                if k not in item or item[k] in (None, "")
            ]
            if item_errors:
                errors.extend(item_errors)
                continue

            try:
                PolicyType(item["policy_type"])
            except ValueError:
                errors.append(f"Item {idx} has invalid policy_type: '{item['policy_type']}'")
                continue

            try:
                RuleAction(item["rule_action"])
            except ValueError:
                errors.append(f"Item {idx} has invalid rule_action: '{item['rule_action']}'")
                continue

            try:
                rule = PolicyRule.from_dict(item)
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(f"Item {idx} failed schema conversion: {exc}")
                continue

            self._register_rule(rule)
            parsed_rules.append(rule)

        return parsed_rules, errors

    def _find_companion_policy(self, file_path: str, full_text: str) -> Optional[Dict[str, Any]]:
        parent_dir = os.path.dirname(os.path.abspath(file_path))
        pdf_stem = os.path.splitext(os.path.basename(file_path))[0].upper()
        for fname in sorted(os.listdir(parent_dir)):
            lower = fname.lower()
            if not lower.endswith((".json", ".yaml", ".yml")):
                continue
            fpath = os.path.join(parent_dir, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    raw = yaml.safe_load(f) if lower.endswith((".yaml", ".yml")) else json.load(f)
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

    def _extract_standalone_pdf_policy(self, file_path: str, full_text: str) -> Optional[Dict[str, Any]]:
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
        basename = os.path.basename(file_path)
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

    def _parse_standalone_pdf(self, file_path: str, full_text: str) -> Tuple[List[PolicyRule], List[str]]:
        standalone = self._extract_standalone_pdf_policy(file_path, full_text)
        if standalone is None:
            return [], [
                f"Standalone policy PDF '{os.path.basename(file_path)}' lacks structured policy ID/paragraph "
                "and has no matching companion JSON policy."
            ]
        return self._parse_policy_items([standalone])

    def parse_pdf_policy(self, file_path: str) -> Tuple[List[PolicyRule], List[str]]:
        """Extracts policy text from a PDF and matches companion JSON rules or parses standalone metadata."""
        try:
            full_text = _read_pdf_text(file_path)
        except Exception as e:
            return [], [f"Failed to read policy PDF: {str(e)}"]

        companion = self._find_companion_policy(file_path, full_text)
        if companion is not None:
            return self._parse_policy_items([companion])

        return self._parse_standalone_pdf(file_path, full_text)

    def parse_file(self, file_path: str) -> Tuple[List[PolicyRule], List[str]]:
        """Parses a policy document JSON, YAML, or PDF file."""
        if not os.path.exists(file_path):
            return [], [f"Policy file not found: {file_path}"]

        lower = file_path.lower()
        if lower.endswith(".pdf"):
            return self.parse_pdf_policy(file_path)

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) if lower.endswith((".yaml", ".yml")) else json.load(f)
        except Exception as e:
            return [], [f"Failed to parse policy file syntax: {str(e)}"]

        return self._parse_policy_items(data)

    def load_directory(self, dir_path: str) -> Dict[str, Any]:
        """Loads and indexes all policy files in a directory."""
        results = {"loaded_rules": 0, "failed_files": 0, "errors": {}}
        if not os.path.exists(dir_path):
            results["errors"]["dir"] = [f"Directory does not exist: {dir_path}"]
            return results

        entries = sorted(os.listdir(dir_path))
        structured = [f for f in entries if f.lower().endswith((".json", ".yaml", ".yml"))]
        pdfs = [f for f in entries if f.lower().endswith(".pdf")]

        for filename in structured:
            filepath = os.path.join(dir_path, filename)
            rules, errs = self.parse_file(filepath)
            if errs:
                results["failed_files"] += 1
                results["errors"][filename] = errs
            else:
                results["loaded_rules"] += len(rules)

        # Structured files in dir_path are already loaded; skip PDFs matched by stem or body text
        # without re-reading sibling JSON/YAML files or overwriting richer structured rules.
        loaded_policy_ids = tuple(self.policies)
        loaded_norm_ids = [nid for pid in loaded_policy_ids if (nid := _normalize_policy_id(pid))]
        for filename in pdfs:
            stem = os.path.splitext(filename)[0].upper()
            if any(nid in stem for nid in loaded_norm_ids):
                continue
            filepath = os.path.join(dir_path, filename)
            try:
                full_text = _read_pdf_text(filepath)
            except Exception as e:
                results["failed_files"] += 1
                results["errors"][filename] = [f"Failed to read policy PDF: {str(e)}"]
                continue
            if any(pid in full_text for pid in loaded_policy_ids):
                continue
            rules, errs = self._parse_standalone_pdf(filepath, full_text)
            if errs:
                results["failed_files"] += 1
                results["errors"][filename] = errs
            else:
                results["loaded_rules"] += len(rules)

        return results

    def get_policy(self, policy_id: str) -> Optional[PolicyRule]:
        return self.policies.get(policy_id)

    def get_rules_for_procedure(self, procedure_code: str) -> List[PolicyRule]:
        return self.code_to_policies.get(procedure_code, [])

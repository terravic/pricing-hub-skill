"""Policy and Clinical Guideline Ingestion Parser."""

import json
import os
import re
from typing import Dict, List, Any, Tuple, Optional
import yaml
from src.models.policy_models import PolicyRule, PolicyType, RuleAction


class PolicyParser:
    """Parses and indexes CMS LCD/NCD and Commercial Payer Reimbursement Policies."""

    def __init__(self):
        self.policies: Dict[str, PolicyRule] = {}
        self.code_to_policies: Dict[str, List[PolicyRule]] = {}

    def _register_rule(self, rule: PolicyRule) -> None:
        """Registers a PolicyRule while replacing any prior index entries for the same policy_id."""
        old_rule = self.policies.get(rule.policy_id)
        if old_rule is not None:
            for code in old_rule.target_procedure_codes:
                if code in self.code_to_policies:
                    self.code_to_policies[code] = [
                        r for r in self.code_to_policies[code] if r.policy_id != rule.policy_id
                    ]

        self.policies[rule.policy_id] = rule
        for code in rule.target_procedure_codes:
            existing = self.code_to_policies.setdefault(code, [])
            existing[:] = [r for r in existing if r.policy_id != rule.policy_id]
            existing.append(rule)

    def _parse_policy_items(self, data: Any) -> Tuple[List[PolicyRule], List[str]]:
        errors: List[str] = []
        if isinstance(data, dict):
            data = [data]
        elif not isinstance(data, list):
            return [], [f"Policy payload must be a JSON/YAML object or array, got {type(data).__name__}"]

        required = [
            "policy_id",
            "policy_title",
            "policy_type",
            "paragraph_id",
            "rule_action",
            "citation_text",
            "rule_description",
        ]
        parsed_rules: List[PolicyRule] = []
        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                errors.append(f"Item {idx} must be an object, got {type(item).__name__}")
                continue

            item_errors = [f"Item {idx} missing '{k}'" for k in required if k not in item or item[k] in (None, "")]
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

    def parse_pdf_policy(self, file_path: str) -> Tuple[List[PolicyRule], List[str]]:
        """Extracts policy text from a PDF and matches companion JSON rules or parses standalone metadata."""
        import pypdf

        try:
            reader = pypdf.PdfReader(file_path)
            full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:
            return [], [f"Failed to read policy PDF: {str(e)}"]

        # Look for matching structured policy in companion JSON/YAML files in the same directory
        parent_dir = os.path.dirname(os.path.abspath(file_path))
        pdf_stem = os.path.splitext(os.path.basename(file_path))[0].upper()
        for fname in sorted(os.listdir(parent_dir)):
            if not fname.lower().endswith((".json", ".yaml", ".yml")):
                continue
            fpath = os.path.join(parent_dir, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    raw = yaml.safe_load(f) if fname.lower().endswith((".yaml", ".yml")) else json.load(f)
            except Exception:
                continue
            items = [raw] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            for item in items:
                if not isinstance(item, dict) or not item.get("policy_id"):
                    continue
                pid = str(item["policy_id"])
                norm_pid = re.sub(r"[^A-Z0-9]+", "_", pid.upper()).strip("_")
                if pid in full_text or (norm_pid and norm_pid in pdf_stem):
                    return self._parse_policy_items([item])

        # Standalone PDF fallback: extract core metadata from PDF text
        pid_match = re.search(r"\b((?:CMS-(?:NCD|LCD)-[A-Z0-9.]+)|(?:PAYER-RP-\d+))\b", full_text)
        para_match = re.search(r"(Paragraph\s+[\d.()a-zA-Z]+)", full_text)
        if not pid_match or not para_match:
            return [], [
                f"Standalone policy PDF '{os.path.basename(file_path)}' lacks structured policy ID/paragraph "
                "and has no matching companion JSON policy."
            ]

        policy_id = pid_match.group(1)
        if policy_id.startswith("CMS-NCD"):
            policy_type = PolicyType.CMS_NCD.value
        elif policy_id.startswith("CMS-LCD"):
            policy_type = PolicyType.CMS_LCD.value
        else:
            policy_type = PolicyType.COMMERCIAL_REIMBURSEMENT.value

        carc_match = re.search(r"\b(CO-\d+)\b", full_text)
        rule_action = RuleAction.DENY.value if carc_match else RuleAction.ALLOW.value
        target_codes = list(dict.fromkeys(re.findall(r"\b\d{5}(?:-(?:26|TC))?\b", full_text)))
        first_line = next((ln.strip() for ln in full_text.splitlines() if ln.strip()), policy_id)

        item = {
            "policy_id": policy_id,
            "policy_title": first_line,
            "policy_type": policy_type,
            "paragraph_id": para_match.group(1),
            "target_procedure_codes": target_codes,
            "rule_action": rule_action,
            "citation_text": f"{policy_id}, {para_match.group(1)} ({os.path.basename(file_path)})",
            "rule_description": f"Extracted from standalone PDF {os.path.basename(file_path)}",
            "denial_carc": carc_match.group(1) if carc_match else None,
        }
        return self._parse_policy_items([item])

    def parse_file(self, file_path: str) -> Tuple[List[PolicyRule], List[str]]:
        """Parses a policy document JSON, YAML, or PDF file."""
        if not os.path.exists(file_path):
            return [], [f"Policy file not found: {file_path}"]

        if file_path.lower().endswith(".pdf"):
            return self.parse_pdf_policy(file_path)

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                if file_path.lower().endswith((".yaml", ".yml")):
                    data = yaml.safe_load(f)
                else:
                    data = json.load(f)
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

        # Ingest standalone PDFs that do not already have a loaded structured policy
        for filename in pdfs:
            stem = os.path.splitext(filename)[0].upper()
            already_loaded = any(
                re.sub(r"[^A-Z0-9]+", "_", pid.upper()).strip("_") in stem
                for pid in self.policies
            )
            if already_loaded:
                continue
            filepath = os.path.join(dir_path, filename)
            rules, errs = self.parse_pdf_policy(filepath)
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

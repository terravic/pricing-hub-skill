"""Member Pick Cog Simulator."""

import json
import os
from typing import Dict, Any, Optional
from src.config import resolve_data_path


class MemberPickCog:
    """Resolves member eligibility, plan enrollment, and line of business."""

    def __init__(self, benefits_file: Optional[str] = None):
        path = benefits_file or resolve_data_path("benefits", "member_benefits_accumulators.json")
        if not os.path.exists(path):
            raise FileNotFoundError(f"Benefits file not found: {path}")
        with open(path, "r", encoding="utf-8") as f:
            self.members: Dict[str, Any] = json.load(f)

    def resolve_member(self, member_id: str) -> Optional[Dict[str, Any]]:
        record = self.members.get(member_id)
        if not record or not record.get("active", False):
            return None
        return {
            "member_id": record["member_id"],
            "line_of_business": record["line_of_business"],
            "plan_name": record["plan_name"],
            "eligibility_status": "ACTIVE",
        }

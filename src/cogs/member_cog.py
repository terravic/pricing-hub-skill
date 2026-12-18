"""Member Pick Cog Simulator."""

from typing import Dict, Any, Optional
from src.cogs._store import load_member_benefits


class MemberPickCog:
    """Resolves member eligibility, plan enrollment, and line of business."""

    def __init__(self, benefits_file: Optional[str] = None):
        self.members: Dict[str, Any] = load_member_benefits(benefits_file)

    def resolve_member(self, member_id: str) -> Optional[Dict[str, Any]]:
        record = self.members.get(member_id)
        if not isinstance(record, dict) or not record.get("active", False):
            return None
        return {
            "member_id": record["member_id"],
            "line_of_business": record["line_of_business"],
            "plan_name": record["plan_name"],
            "eligibility_status": "ACTIVE",
        }

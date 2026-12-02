"""Who a submission counts against (TS-E7-09, PO decision 2026-12-02): the **sourcer**.

The ATS records who sourced a candidate (`sourcer_id`, an ATS team member) and who uploaded it
(`recruiter_email`). Bulk uploads often come from the admin account, so the uploader is not the
person accountable. The audit, the lead's queue and the scorecards use the sourcer; only when the
ATS has no sourcer do they fall back to the uploader, and say so (`attributedTo: uploader`).

`ownerKey` is the scorecard grouping key: `tm:<team member id>` or `email:<uploader email>`.
Names are ATS team names (staff, not candidates).
"""

from __future__ import annotations

from typing import Any


def owner_of(sub: dict[str, Any], team: dict[int, str]) -> dict[str, Any]:
    by = sub.get("submittedBy") or {}
    sourcer = by.get("sourcerId")
    if isinstance(sourcer, int) and sourcer > 0:
        return {
            "attributedTo": "sourcer",
            "sourcerId": sourcer,
            "ownerKey": f"tm:{sourcer}",
            "ownerName": team.get(sourcer) or f"Team member {sourcer}",
        }
    email = str(by.get("recruiterEmail") or "").lower()
    return {
        "attributedTo": "uploader",
        "sourcerId": None,
        "ownerKey": f"email:{email}",
        "ownerName": str(by.get("recruiterName") or "") or email or "Unknown",
    }

"""Automatic submission audit after each connector sync (TS-E7-04; FR-AUD-1, FR-AUD-7; KPI-7).

Every connector cycle (5 minutes) audits up to `limit` submissions (candidates with a
`requirementRef`) that are new or changed. A submission version is audited once: its audit key is
a hash of the audit version, the submission's `sourceHash`, its CV (`cvParse` file and status) and
its requirement (`sourceHash` and constraints version). A change to any of them audits again and
appends a new version; the old versions stay as history.

- Results go to TalentScout's `submission_audits` collection, with a short `auditState` on the
  candidate. Nothing is ever written to the ATS (FR-AUD-7): the connector reads the ATS through
  a SELECT-only role and this step only touches MongoDB.
- `pending` (CV not parsed yet) is not saved: the submission is tried again next cycle.
- Counts only in the log; no candidate data.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime
from typing import Any

from app.audit.checks import AUDIT_VERSION, AuditConfig, audit_submission
from app.audit.owner import owner_of


def config_from_env() -> AuditConfig:
    """PO defaults (2026-11-30) unless set: review below 60; the audit is live from 2026-12-01."""
    defaults = AuditConfig()
    live = os.getenv("AUDIT_LIVE_FROM")
    return AuditConfig(
        review_below=int(os.getenv("AUDIT_REVIEW_BELOW", str(defaults.review_below))),
        live_from=date.fromisoformat(live) if live else defaults.live_from,
    )


def audit_key(sub: dict[str, Any], req: dict[str, Any], detail: bool = False, dup: dict | None = None) -> str:
    """`detail`: the detail-accuracy check (local model) is part of this audit (TS-E7-01)."""
    cv = sub.get("cvParse") or {}
    parts = [AUDIT_VERSION, sub.get("sourceHash"), cv.get("fileSha256"), cv.get("status"),
             req.get("sourceHash"), req.get("constraintsVersion")]  # fmt: skip
    if req.get("openQuestionList"):  # TS-E1-10: answering or dismissing a question re-audits
        parts.append(sorted((q.get("id"), q.get("text")) for q in req["openQuestionList"]))
    if dup:  # TS-E7-03: becoming (or no longer being) a duplicate re-audits
        parts.append([dup.get("result"), dup.get("duplicateOf"), dup.get("possibleDuplicateOf")])
    if detail:  # the model checks: detail accuracy (TS-E7-01) and must-have evidence (TS-E3-03)
        from app.audit.detail import PROMPT_VERSION as DETAIL
        from app.audit.musthave import PROMPT_VERSION as MUST
        from app.audit.musthave import mandatory_skills

        parts += [DETAIL, MUST, mandatory_skills(req)]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:32]


def audit_submissions(
    store: Any,
    limit: int,
    as_of: date | None = None,
    cfg: AuditConfig | None = None,
    router: Any = None,
    llm_limit: int = 20,
    audit_sink: Any = None,
) -> dict:
    """`router`: when given, parsed CVs also get the detail-accuracy check on the local model,
    at most `llm_limit` per cycle (the rest wait for the next cycle)."""
    from app.audit.detail import detail_accuracy
    from app.audit.events import Audit, new_run_id
    from app.audit.musthave import must_have
    from app.audit.quality import verify
    from app.llm.router import AllRoutesFailed

    as_of = as_of or datetime.now(UTC).date()
    cfg = cfg or config_from_env()
    counts = {"submissions": 0, "audited": 0, "unchanged": 0, "pending": 0, "no_requirement": 0,
              "detail": 0,
        "qualityRemoved": 0, "deferred": 0, "reattributed": 0}  # fmt: skip
    statuses: dict[str, int] = {}
    requirements: dict[str, dict[str, Any] | None] = {}
    todo = []
    from app.audit.detail import cv_text
    from app.audit.duplicates import duplicate_check, find_duplicates

    # Duplicates need every submission at once; contact details are hashed in memory only.
    dups = find_duplicates(store.submission_contacts(), lambda s: cv_text(store.cv_sections(s["atsId"])))
    team = store.team_names()  # TS-E7-09: names of sourcers (ATS team), empty until the grant is applied
    for sub in store.submissions_for_audit():
        counts["submissions"] += 1
        owner = owner_of(sub, team)
        state = sub.get("auditState") or {}
        if state.get("key") and (state.get("owner"), state.get("ownerName")) != (
            owner["ownerKey"],
            owner["ownerName"],
        ):
            store.set_owner(
                sub["atsId"], sub["externalRef"], owner
            )  # same audit, counted against the sourcer
            counts["reattributed"] += 1
        ref = sub["requirementRef"]
        if ref not in requirements:
            requirements[ref] = store.requirement(ref)
        req = requirements[ref]
        if req is None:  # the connector syncs requirements first; a gap is reported, not guessed
            counts["no_requirement"] += 1
            continue
        wants_detail = router is not None and (sub.get("cvParse") or {}).get("status") == "parsed"
        dup = dups.get(sub["externalRef"])
        key = audit_key(sub, req, wants_detail, dup)
        if (sub.get("auditState") or {}).get("key") == key:
            counts["unchanged"] += 1
            continue
        todo.append((sub, req, key, wants_detail, dup, owner))
    llm_down = False
    for sub, req, key, wants_detail, dup, owner in todo[:limit]:
        extra, saved_key = {}, key
        if wants_detail and not llm_down:
            if counts["detail"] >= llm_limit:
                counts["deferred"] += 1  # the model's share of this cycle is used up
                continue
            audit = Audit(audit_sink, new_run_id(), "agent:audit") if audit_sink else None
            try:
                cv = store.cv_sections(sub["atsId"])
                extra["detail_accuracy"] = detail_accuracy(sub, cv, router, audit)
                must = must_have(req, cv, router, audit)
                if must is not None:  # no mandatory skills on the requirement yet: nothing to check
                    extra["must_have"] = must
                # TS-E3-04: the Quality agent re-checks every quote against the CV before a lead sees it.
                extra, problems = verify(extra, cv)
                counts["qualityRemoved"] += len(problems)
                if audit and problems:  # counts only, never the quotes
                    audit.event("observation", kind="quality", unsupported=len(problems))
                counts["detail"] += 1
            except AllRoutesFailed:
                extra = {}
                llm_down = True  # Ollama not reachable: rules only now, the model check later
        if wants_detail and "detail_accuracy" not in extra:
            saved_key = audit_key(sub, req, detail=False, dup=dup)
            if (sub.get("auditState") or {}).get("key") == saved_key:
                counts["unchanged"] += 1  # rules result already saved; no new version until the model runs
                continue
        if dup:
            extra["duplicates"] = duplicate_check(dup)
        result = audit_submission(sub, req, as_of, cfg, extra_checks=extra)
        if result["status"] == "pending":
            counts["pending"] += 1
            continue
        now = datetime.now(UTC)
        store.save_audit(sub["atsId"], {**result, **owner, "auditKey": saved_key, "auditedAt": now},
                         {"key": saved_key, "status": result["status"], "score": result.get("score"),
                          "toReview": result.get("toReview"), "at": now,
                          "owner": owner["ownerKey"], "ownerName": owner["ownerName"]})  # fmt: skip
        counts["audited"] += 1
        statuses[result["status"]] = statuses.get(result["status"], 0) + 1
    counts["remaining"] = max(0, len(todo) - limit)
    counts["modelDown"] = llm_down
    return {**counts, "statuses": statuses}

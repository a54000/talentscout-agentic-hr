"""The recruitment tool catalogue (TS-E4-01, LLD section 7): every tool an agent may call.

Each tool declares its input as a Pydantic model (published as JSON Schema), the scope a session
needs to call it (TS-E4-03), and whether it changes data (`side_effecting`: needs an `approvalId`
from an approval record, TS-E5-05). Arguments are validated before a handler runs, so invalid
arguments return a structured error and nothing is read or written.

Candidate tools never return contact details: those stay in `candidates.pii` (BR-4); CV text is
the masked sections only.

Tools whose feature is built in a later story are listed (so agents and tests see the whole
catalogue) but answer `not_available` with that story's id.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.pitch.drive import DriveBrief
from app.pitch.search import PitchBrief

REF = r"^ats:\d+$"
APPROVAL_ID_PATTERN = r"^apr_[0-9a-f]{32}$"  # TS-E5-05: an approval record's id
IDEMPOTENCY_KEY = r"^[A-Za-z0-9:_.-]{8,160}$"  # TS-E4-04: e.g. <runId>:<step>:<tool>:<n>


class Backend(Protocol):
    """What the tools read (MongoDB in the service, memory in tests). Never contact details."""

    def requirement(self, ref: str) -> dict[str, Any] | None: ...
    def candidate(self, ref: str) -> dict[str, Any] | None: ...
    def funnel(self, requirement_ref: str) -> dict[str, int]: ...
    def approval(self, approval_id: str) -> dict[str, Any] | None: ...
    def run(self, run_id: str) -> dict[str, Any] | None: ...
    # TS-E4-04: side effects run once per idempotency key, even when a resumed run repeats a step.
    def done_call(self, key: str) -> dict[str, Any] | None: ...
    def record_call(self, key: str, tool: str, result: dict[str, Any]) -> dict[str, Any]: ...
    # TS-E8-04: verification email
    def message(self, message_id: str) -> dict[str, Any] | None: ...
    def mark_message(self, message_id: str, fields: dict[str, Any]) -> None: ...
    def sent_count(self, since: datetime) -> int: ...
    def is_opted_out(self, email: str) -> bool: ...
    def send_email(self, to: str, subject: str, body: str, message_id: str) -> str: ...
    # TS-E4-05: long-term feedback memory. Embeddings come from the local model only.
    def embed(self, texts: list[str]) -> list[list[float]]: ...
    def candidate_names(self, ref: str) -> tuple[str, ...]: ...
    def save_feedback(self, note: dict[str, Any]) -> None: ...
    def feedback(self, role_family: str | None, limit: int = 500) -> list[dict[str, Any]]: ...
    # TS-E2-04: hybrid pool search (vector + keyword over masked CV chunks, hard filters first)
    def search_pool(
        self,
        requirement: dict[str, Any],
        query: str,
        limit: int,
        mode: str,
        strategies: list[str] | None = None,
    ) -> dict[str, Any]: ...
    # TS-E9-01: {ref: {verification, verifiedAt, auditStatus}} for trust ranking; never contact details
    def trust_signals(self, refs: list[str]) -> dict[str, dict[str, Any]]: ...
    # TS-E9-03: the search pool's filter fields (no contact details), for counts only
    def pool(self) -> list[dict[str, Any]]: ...


class ToolError(Exception):
    """A structured tool error: `code` for programs, `message` for people, never document text."""

    def __init__(self, code: str, message: str, fields: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.fields = code, message, fields or []

    def as_dict(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                **({"fields": self.fields} if self.fields else {}),
            }
        }


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- inputs ----------------------------------------------------------------------------------------
class JdParseIn(Strict):
    jdText: str = Field(min_length=1, max_length=20_000, description="The job description (untrusted text)")
    atsTitle: str | None = Field(default=None, max_length=200)


class AtsFields(Strict):
    currentRole: str = Field(default="", max_length=200)
    currentCompany: str = Field(default="", max_length=200)
    experienceYears: str = Field(default="", max_length=50)
    keySkills: str = Field(default="", max_length=2000)
    location: str = Field(default="", max_length=200)
    candidateName: str = Field(
        default="", max_length=200, description="Used only to scrub the name from the output"
    )


class ResumeParseIn(Strict):
    cvText: str = Field(
        min_length=1, max_length=60_000, description="CV text (candidate PII; local use only)"
    )
    atsFields: AtsFields | None = None


class RequirementRef(Strict):
    requirementRef: str = Field(pattern=REF)


class CandidateRef(Strict):
    candidateRef: str = Field(pattern=REF)


class ChunksIn(Strict):
    candidateRef: str = Field(pattern=REF)
    sections: list[str] | None = Field(
        default=None, max_length=10, description="Only these CV sections, e.g. experience"
    )


class SearchIn(Strict):
    requirementRef: str = Field(pattern=REF, description="Its mandatory constraints are the hard filters")
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=20, ge=1, le=100)
    mode: Literal["hybrid", "vector", "keyword"] = Field(
        default="hybrid", description="hybrid = vector + keyword fused with RRF (TS-E2-04)"
    )
    strategies: list[Literal["serving_notice", "alternative_titles", "adjacent_skills"]] = Field(
        default_factory=list,
        max_length=3,
        description="TS-E3-02: how values are read, never a limit: serving notice, titles, skill aliases",
    )


class Claim(Strict):
    quote: str = Field(min_length=1, max_length=500)


class EvidenceIn(Strict):
    candidateRef: str = Field(pattern=REF)
    claims: list[Claim] = Field(min_length=1, max_length=30)


class PolicyIn(Strict):
    requirementRef: str = Field(pattern=REF)
    candidateRef: str = Field(pattern=REF)


class FeedbackSearchIn(Strict):
    requirementRef: str = Field(pattern=REF)
    limit: int = Field(default=5, ge=1, le=20)


class FeedbackSaveIn(Strict):
    approvalId: str = Field(
        pattern=APPROVAL_ID_PATTERN, description="The approval this feedback comes from (BR-5)"
    )
    requirementRef: str = Field(pattern=REF)
    candidateRef: str = Field(pattern=REF, description="The candidate the recruiter rejected")
    text: str = Field(min_length=5, max_length=500, description="The rejection reason, as approved")
    idempotencyKey: str = Field(
        pattern=IDEMPOTENCY_KEY, description="Same key = same call: it runs once (TS-E4-04)"
    )


class MessageSendIn(Strict):
    approvalId: str = Field(
        pattern=APPROVAL_ID_PATTERN, description="The lead's approval of the batch (BR-5)"
    )
    messageId: str = Field(
        pattern=r"^vm_[0-9a-f]{16}$", description="A drafted, approved verification message"
    )
    idempotencyKey: str = Field(
        pattern=IDEMPOTENCY_KEY, description="Same key = same send: it goes once (TS-E4-04)"
    )
    kind: Literal["first", "followup"] = Field(
        default="first", description="The email, or its one follow-up after 72 h without a reply (TS-E8-07)"
    )


class ShortlistIn(Strict):
    approvalId: str = Field(
        pattern=APPROVAL_ID_PATTERN, description="The recruiter's approval of this shortlist (BR-5)"
    )
    runId: str = Field(pattern=r"^run_\d{14}_[0-9a-f]{8}$")
    candidateRefs: list[str] = Field(min_length=1, max_length=50)
    idempotencyKey: str = Field(
        pattern=IDEMPOTENCY_KEY, description="Same key = same call: it runs once (TS-E4-04)"
    )


# --- handlers --------------------------------------------------------------------------------------
def _jd_parse(_: Backend, a: JdParseIn) -> dict[str, Any]:
    from app.tools.parsers import ParseError, jd_parse

    try:
        return jd_parse(a.jdText, a.atsTitle)
    except ParseError as exc:
        raise ToolError(exc.code, str(exc)) from None


def _resume_parse(_: Backend, a: ResumeParseIn) -> dict[str, Any]:
    from app.tools.parsers import ParseError, resume_parse

    try:
        return resume_parse(a.cvText, a.atsFields.model_dump() if a.atsFields else None)
    except ParseError as exc:
        raise ToolError(exc.code, str(exc)) from None


def _requirement(b: Backend, ref: str) -> dict[str, Any]:
    req = b.requirement(ref)
    if req is None:
        raise ToolError("not_found", f"requirement {ref} not found")
    return req


def _candidate(b: Backend, ref: str) -> dict[str, Any]:
    cand = b.candidate(ref)
    if cand is None:
        raise ToolError("not_found", f"candidate {ref} not found")
    return cand


def _requirement_get(b: Backend, a: RequirementRef) -> dict[str, Any]:
    r = _requirement(b, a.requirementRef)
    keys = ("externalRef", "title", "client", "atsStatus", "constraints", "constraintsVersion", "status")
    out = {k: r.get(k) for k in keys}
    out["mustHave"] = [s.get("name") for s in ((r.get("analysis") or {}).get("must_have") or [])]
    out["openQuestions"] = r.get("openQuestionList") or []
    return out


CANDIDATE_FIELDS = (
    "externalRef", "requirementRef", "status", "currentTitle", "currentCompany", "totalExperienceYears",
    "noticeDays", "servingNotice", "expectedCtcLpa", "currentCtcLpa", "location", "preferredLocations",
    "skills",
)  # fmt: skip


def _candidates_get(b: Backend, a: CandidateRef) -> dict[str, Any]:
    c = _candidate(b, a.candidateRef)
    return {k: c.get(k) for k in CANDIDATE_FIELDS}


def _chunks(b: Backend, a: ChunksIn) -> dict[str, Any]:
    c = _candidate(b, a.candidateRef)
    sections = ((c.get("cvParse") or {}).get("sections")) or []
    if a.sections:
        wanted = {s.lower() for s in a.sections}
        sections = [s for s in sections if str(s.get("name", "")).lower() in wanted]
    return {
        "candidateRef": a.candidateRef,
        "sections": [{"name": s.get("name"), "text": s.get("text")} for s in sections],
    }


def _funnel(b: Backend, a: RequirementRef) -> dict[str, Any]:
    _requirement(b, a.requirementRef)
    return {"requirementRef": a.requirementRef, "byStatus": b.funnel(a.requirementRef)}


def _evidence_verify(b: Backend, a: EvidenceIn) -> dict[str, Any]:
    from app.audit.detail import cv_text
    from app.audit.musthave import _flat

    c = _candidate(b, a.candidateRef)
    text = _flat(cv_text(((c.get("cvParse") or {}).get("sections")) or []))
    if not text:
        raise ToolError("no_cv", f"candidate {a.candidateRef} has no parsed CV")
    return {"results": [{"quote": cl.quote, "inCv": _flat(cl.quote) in text} for cl in a.claims]}


def _policy_check(b: Backend, a: PolicyIn) -> dict[str, Any]:
    from app.audit.checks import constraint_fit, requirement_constraints

    r, c = _requirement(b, a.requirementRef), _candidate(b, a.candidateRef)
    items = constraint_fit(c, requirement_constraints(r), datetime.now(UTC).date())
    return {"items": items, "allWithin": all(v["result"] == "within" for v in items.values())}


MAIL_PER_HOUR, MAIL_PER_DAY = 30, 150  # FR-VER-6; AGENTS_MAIL_PER_HOUR / AGENTS_MAIL_PER_DAY override


def _mail_limits() -> tuple[int, int]:
    import os

    return (int(os.getenv("AGENTS_MAIL_PER_HOUR", str(MAIL_PER_HOUR))),
            int(os.getenv("AGENTS_MAIL_PER_DAY", str(MAIL_PER_DAY))))  # fmt: skip


FOLLOW_UP_PREFIX = (
    "Hello again,\n\nWe wrote to you a few days ago and have not heard back. If you have a minute, "
    "please reply to the email below. This is the only reminder we will send.\n\n"
    "----- Our earlier email -----\n"
)


def _message_send(b: Backend, a: MessageSendIn) -> dict[str, Any]:
    """TS-E8-04: send one approved verification email. A message already sent is not sent again;
    an opted-out address is refused; over the hourly or daily cap the message waits (`queued`).
    Only a real send is recorded under the idempotency key, so a queued or failed message can be
    tried again. The result never contains the address or the text.

    TS-E8-07: `kind: followup` sends the one reminder the batch approval allows: only after the
    first email went out and nothing came back (status still `sent`), and never twice."""
    from datetime import timedelta

    from app.verification.mailer import MailError, MailNotConfigured

    m = b.message(a.messageId)
    if m is None:
        raise ToolError("not_found", f"message {a.messageId} not found")
    follow = a.kind == "followup"
    if follow:
        if (m.get("followUp") or {}).get("status") == "sent":
            return {"messageId": a.messageId, "kind": "followup", "status": "sent", "alreadySent": True}
        if m.get("status") != "sent":
            raise ToolError("not_due", f"message is {m.get('status')}: no follow-up")
    elif m.get("status") in ("sent", "replied", "bounced"):
        return {"messageId": a.messageId, "status": "sent", "alreadySent": True}
    elif m.get("status") not in ("approved", "queued"):
        raise ToolError("not_approved", f"message is {m.get('status')}, not approved")
    if b.is_opted_out(m["to"]):
        b.mark_message(a.messageId, {"followUp.status" if follow else "status": "opted_out"})
        raise ToolError("opted_out", "the candidate has opted out; nothing was sent")
    now = datetime.now(UTC)
    per_hour, per_day = _mail_limits()
    if b.sent_count(now - timedelta(hours=1)) >= per_hour or b.sent_count(now - timedelta(days=1)) >= per_day:
        b.mark_message(a.messageId, {"followUp.status" if follow else "status": "queued"})
        raise ToolError("rate_limited", f"over {per_hour} an hour or {per_day} a day; the message is queued")
    subject = f"Reminder: {m['subject']}" if follow else m["subject"]
    body = FOLLOW_UP_PREFIX + m["body"] if follow else m["body"]
    header_id = f"{a.messageId}-f1" if follow else a.messageId
    try:
        provider_id = b.send_email(m["to"], subject, body, header_id)
    except MailNotConfigured:
        raise ToolError("mail_not_configured", "no mailbox is configured; nothing was sent") from None
    except MailError as exc:
        b.mark_message(a.messageId, {"lastError": str(exc)})
        raise ToolError("send_failed", "the mail server did not accept it; it will be retried") from None
    if follow:
        b.mark_message(
            a.messageId, {"followUp": {"status": "sent", "sentAt": now, "providerMessageId": provider_id}}
        )
        return {"messageId": a.messageId, "kind": "followup", "status": "sent"}
    b.mark_message(a.messageId, {"status": "sent", "sentAt": now, "providerMessageId": provider_id})
    return {"messageId": a.messageId, "status": "sent"}


def _search_hybrid(b: Backend, a: SearchIn) -> dict[str, Any]:
    """TS-E2-04: candidates for a requirement. Its budget, notice, location and experience limits
    are hard filters (nobody outside them ranks); results carry masked CV evidence, never contact
    details."""
    req = _requirement(b, a.requirementRef)
    return {
        "requirementRef": a.requirementRef,
        **b.search_pool(req, a.query, a.limit, a.mode, list(dict.fromkeys(a.strategies))),
    }


def _pitch_search(b: Backend, a: Any) -> dict[str, Any]:
    """TS-E9-01 (FR-PIT-2): the ATS pool for a pitch brief, hard filters first, ranked by fit and then
    trust (recent confirmed verification, clean audit); escalates instead of padding."""
    from app.pitch.search import search_pitch

    return search_pitch(b, a)


def _drive_summary(b: Backend, a: Any) -> dict[str, Any]:
    """TS-E9-03 (FR-PIT-5): counts of available candidates for a hiring drive; never a candidate."""
    from app.pitch.drive import summarise

    return summarise(b.pool(), a)


def _memory_search(b: Backend, a: FeedbackSearchIn) -> dict[str, Any]:
    """TS-E4-05 (FR-MEM-3): feedback from earlier requirements of the same role family, closest
    first. Never embeddings, never candidate refs."""
    from app.memory.feedback import OTHER, QUERY_PREFIX, rank, requirement_profile

    family, query = requirement_profile(_requirement_get(b, RequirementRef(requirementRef=a.requirementRef)))
    notes = b.feedback(None if family == OTHER else family)
    if not notes:
        return {"requirementRef": a.requirementRef, "roleFamily": family, "feedback": []}
    vector = b.embed([QUERY_PREFIX + query])[0]
    return {
        "requirementRef": a.requirementRef,
        "roleFamily": family,
        "feedback": rank(vector, notes, a.limit),
    }


def _memory_save(b: Backend, a: FeedbackSaveIn) -> dict[str, Any]:
    """TS-E4-05 (FR-MEM-2): store an approved rejection reason, masked, embedded (local model) and
    tagged by role family. The approval check (check_approval) already proved the recruiter gave
    exactly this reason for this candidate on a run for this requirement."""
    import hashlib

    from app.ingest.cv import mask
    from app.memory.feedback import DOC_PREFIX, requirement_profile

    family, _ = requirement_profile(_requirement_get(b, RequirementRef(requirementRef=a.requirementRef)))
    text = mask(a.text.strip(), b.candidate_names(a.candidateRef))
    note_id = "fb_" + hashlib.sha256(f"{a.approvalId}|{a.candidateRef}".encode()).hexdigest()[:24]
    b.save_feedback({"_id": note_id, "roleFamily": family, "text": text,
                     "embedding": b.embed([DOC_PREFIX + text])[0], "requirementRef": a.requirementRef,
                     "candidateRef": a.candidateRef, "sourceApprovalId": a.approvalId,
                     "createdAt": datetime.now(UTC)})  # fmt: skip
    return {"feedbackId": note_id, "roleFamily": family, "saved": True}


def _not_available(story: str) -> Callable[[Backend, Any], dict[str, Any]]:
    def handler(_: Backend, __: Any) -> dict[str, Any]:
        raise ToolError("not_available", f"this tool is built in {story}")

    return handler


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    model: type[Strict]
    scope: str
    handler: Callable[[Backend, Any], dict[str, Any]]
    side_effecting: bool = False

    def input_schema(self) -> dict[str, Any]:
        return self.model.model_json_schema()


CATALOGUE: tuple[Tool, ...] = (
    Tool(
        "jd.parse",
        "Parse a job description with the HR Guru parser (deterministic, local).",
        JdParseIn,
        "requirements:read",
        _jd_parse,
    ),
    Tool(
        "resume.parse",
        "Parse a CV with the HR Guru parser; contact details are scrubbed from the output.",
        ResumeParseIn,
        "candidates:read",
        _resume_parse,
    ),
    Tool(
        "requirement.get",
        "A requirement: title, client, mandatory constraints, must-have skills, open questions.",
        RequirementRef,
        "requirements:read",
        _requirement_get,
    ),
    Tool(
        "candidates.search_hybrid",
        "Hybrid (keyword + vector) candidate search for a requirement.",
        SearchIn,
        "candidates:read",
        _search_hybrid,
    ),
    Tool(
        "pitch.search",
        "Candidates in the ATS pool for a client pitch brief, ranked by fit then trust; never padded.",
        PitchBrief,
        "candidates:read",
        _pitch_search,
    ),
    Tool(
        "pitch.drive_summary",
        "Counts of available candidates for a hiring drive by skill, experience, location and notice.",
        DriveBrief,
        "candidates:read",
        _drive_summary,
    ),
    Tool(
        "candidates.funnel",
        "Candidates linked to a requirement, counted by ATS status.",
        RequirementRef,
        "candidates:read",
        _funnel,
    ),
    Tool(
        "candidates.get",
        "A candidate's profile fields (never contact details).",
        CandidateRef,
        "candidates:read",
        _candidates_get,
    ),
    Tool(
        "candidates.get_resume_chunks",
        "The candidate's CV as masked sections (no contact details).",
        ChunksIn,
        "candidates:read",
        _chunks,
    ),
    Tool(
        "evidence.verify",
        "Check that each quote appears in the candidate's CV.",
        EvidenceIn,
        "candidates:read",
        _evidence_verify,
    ),
    Tool(
        "policy.check",
        "Check a candidate against the requirement's mandatory constraints (CTC, notice, location).",
        PolicyIn,
        "policy:check",
        _policy_check,
    ),
    Tool(
        "memory.search_feedback",
        "Recruiter feedback from earlier, similar requirements.",
        FeedbackSearchIn,
        "memory:read",
        _memory_search,
    ),
    Tool(
        "memory.save_feedback",
        "Save approved recruiter feedback (needs the approval id).",
        FeedbackSaveIn,
        "memory:write",
        _memory_save,
        side_effecting=True,
    ),
    Tool(
        "message.send",
        "Send one approved verification email (needs the lead's batch approval; rate-limited).",
        MessageSendIn,
        "messages:send",
        _message_send,
        side_effecting=True,
    ),
    Tool(
        "shortlist.finalise",
        "Finalise an approved shortlist (needs the recruiter's approval id).",
        ShortlistIn,
        "shortlist:write",
        _not_available("the sourcing agent stories (UC-001)"),
        side_effecting=True,
    ),
)
BY_NAME = {t.name: t for t in CATALOGUE}

# TS-E4-03 (NFR-1): what each agent's MCP session may use. A tool outside these scopes is neither
# listed nor callable for that agent; a call is refused with `scope_denied` and audited
# (`guardrail_block`). Side-effecting scopes (shortlist:write, memory:write) belong to the
# supervisor alone, which acts only after a recruiter's approval (TS-E3-06, TS-E5-05).
AGENT_SCOPES: dict[str, frozenset[str]] = {
    "requirement": frozenset({"requirements:read"}),
    "sourcing": frozenset({"requirements:read", "candidates:read", "memory:read"}),
    "screening": frozenset({"requirements:read", "candidates:read", "policy:check"}),
    "quality": frozenset({"candidates:read", "policy:check"}),
    "supervisor": frozenset(
        {"requirements:read", "candidates:read", "shortlist:write", "memory:write", "messages:send"}
    ),
}


def allowed(agent: str | None, tool: Tool) -> bool:
    return tool.scope in AGENT_SCOPES.get(agent or "", frozenset())


def check_approval(backend: Backend, tool: Tool, args: dict[str, Any]) -> None:
    """TS-E5-05 (BR-5): a side-effecting tool runs only with the id of a recruiter's approval that
    covers exactly this action. Raises ToolError approval_required / approval_invalid /
    approval_mismatch; checked before argument validation, so every attempt is gated."""
    import re

    if not tool.side_effecting:
        return
    approval_id = args.get("approvalId") if isinstance(args, dict) else None
    if not approval_id:
        raise ToolError("approval_required", f"{tool.name} needs the id of a recruiter's approval")
    if not isinstance(approval_id, str) or not re.match(APPROVAL_ID_PATTERN, approval_id):
        raise ToolError("approval_invalid", "not an approval id")
    approval = backend.approval(approval_id)
    if approval is None:
        raise ToolError("approval_invalid", "no such approval")
    approved = {d.get("item") for d in approval.get("decisions") or [] if d.get("decision") == "approve"}
    if tool.name == "shortlist.finalise":
        if approval.get("kind") != "shortlist" or approval.get("runId") != args.get("runId"):
            raise ToolError(
                "approval_mismatch", "the approval is for a different run or is not a shortlist approval"
            )
        refs = args.get("candidateRefs") or []
        if not isinstance(refs, list) or not refs or not set(refs) <= approved:
            raise ToolError(
                "approval_mismatch", "the approval does not cover every candidate in this shortlist"
            )
    elif tool.name == "message.send":  # TS-E8-04: the lead approved this very message's batch
        message = backend.message(str(args.get("messageId")))
        same_batch = message is not None and message.get("batchId") == approval.get("batchId")
        if (
            approval.get("kind") != "verification_batch"
            or not same_batch
            or args.get("messageId") not in approved
        ):
            raise ToolError("approval_mismatch", "the approval does not cover this message")
    elif tool.name == "memory.save_feedback":
        run = backend.run(str(approval.get("runId")))
        if run is None or run.get("requirementRef") != args.get("requirementRef"):
            raise ToolError("approval_mismatch", "the approval is for a run on a different requirement")
        # TS-E4-05: only what the recruiter actually said at the gate, for that candidate
        said = {(d.get("item"), str(d.get("reason") or "").strip()) for d in approval.get("decisions") or []
                if d.get("decision") == "reject"}  # fmt: skip
        if (args.get("candidateRef"), str(args.get("text") or "").strip()) not in said:
            raise ToolError("approval_mismatch", "the approval holds no such rejection reason")


def call(backend: Backend, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Validate, then run. Raises ToolError (unknown tool, invalid arguments, not found, ...)."""
    from pydantic import ValidationError

    tool = BY_NAME.get(name)
    if tool is None:
        raise ToolError("unknown_tool", f"no tool named {name!r}")
    check_approval(backend, tool, arguments or {})
    try:
        args = tool.model.model_validate(arguments or {})
    except ValidationError as exc:
        fields = [
            {"field": ".".join(str(p) for p in e["loc"]) or "(arguments)", "message": e["msg"]}
            for e in exc.errors()
        ]
        raise ToolError("invalid_arguments", f"invalid arguments for {name}", fields) from None
    if not tool.side_effecting:
        return tool.handler(backend, args)
    # TS-E4-04: a side effect runs once per key; a repeat (a resumed run redoing its step) gets the
    # stored result back and changes nothing.
    key = args.idempotencyKey
    prior = backend.done_call(key)
    if prior is not None:
        if prior.get("tool") != name:
            raise ToolError("idempotency_conflict", "this idempotency key was used for another tool")
        return {**prior["result"], "replayed": True}
    return backend.record_call(key, name, tool.handler(backend, args))

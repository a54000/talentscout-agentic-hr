"""TS-E7-01: recruiter entries vs CV facts. Facts from the local model, grounded in CV quotes."""

import json
import re
from datetime import date

import httpx
import pytest

from app.audit import detail as dt
from app.audit.checks import audit_submission
from app.audit.events import Audit, MemoryAuditSink
from app.audit.pipeline import audit_submissions
from app.connector.mapping import candidate_doc
from app.connector.store import MemoryStore
from app.ingest.cv import mask, sections
from app.llm.router import AllRoutesFailed, PolicyViolation, Router, default_routes
from app.synthetic.generate import REQUIREMENTS, Generator

AS_OF = date(2026, 11, 30)


def fake_model_reply(cv: str) -> dict:
    """What a careful local model returns for the synthetic CV layout (quotes copied from the CV)."""

    def grab(pattern, cast=str):
        m = re.search(pattern, cv)
        return {"value": cast(m.group(1)), "quote": m.group(0)} if m else {"value": None, "quote": ""}

    role = re.search(r"EXPERIENCE\n([^,\n]+), ([^,\n]+), ", cv)
    return {
        "total_experience_years": grab(r"Total experience: (\d+(?:\.\d+)?) years", float),
        "current_role": {"value": role.group(1), "quote": role.group(0).split("\n")[1]} if role else {},
        "current_company": {"value": role.group(2), "quote": role.group(0).split("\n")[1]} if role else {},
        "location": grab(r"Location: ([A-Za-z ]+)"),
        "notice_period_days": grab(r"Notice period: (\d+) days", int),
        "current_ctc_lpa": grab(r"Current CTC: (\d+(?:\.\d+)?) LPA", float),
    }


class FakeOllama:
    def __init__(self, reply=fake_model_reply, down=False):
        self.reply, self.down, self.calls = reply, down, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"  # local only
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        body = json.loads(request.content)
        self.calls.append(body)
        cv = body["messages"][0]["content"].split("<cv>\n", 1)[1].rsplit("\n</cv>", 1)[0]
        content = json.dumps(self.reply(cv))
        return httpx.Response(
            200, json={"message": {"content": content}, "prompt_eval_count": 900, "eval_count": 120}
        )


def router(ollama, plans=None):
    client = httpx.Client(transport=httpx.MockTransport(ollama))
    return Router(default_routes("http://127.0.0.1:11434", "llama3.1:8b"), plans=plans, client=client, env={})


def masked_sections(cv_text: str, name: str) -> list[dict]:
    return [{"name": s["name"], "text": mask(s["text"], (name,))} for s in sections(cv_text)]


@pytest.fixture(scope="module")
def synthetic():
    gen = Generator(42, AS_OF).run()
    labels = {lab["syntheticKey"]: lab for lab in gen.audit_labels}
    rows = [r for r in gen.rows if r["syntheticKey"] in labels]
    return rows, labels


def submission(row, i=1):
    doc = candidate_doc({**row, "id": i, "requirement_id": 7}, f"h{i}")
    doc["cvParse"] = (
        {
            "status": "parsed",
            "fileSha256": f"f{i}",
            "sections": masked_sections(row["cvText"], row["candidate_name"]),
        }
        if row["cvText"]
        else {}
    )
    if not row["cvText"]:
        doc["cv"] = None
    return doc


def test_entered_12_years_with_a_cv_showing_6_is_a_mismatch_with_the_cv_quote(synthetic):
    rows, labels = synthetic
    row = next(
        r
        for r in rows
        if labels[r["syntheticKey"]]["scenario"] == "experience_mismatch"
        and r["requirementKey"] == "REQ-JAVA"
    )
    sub = submission(row)
    out = dt.detail_accuracy(sub, sub["cvParse"]["sections"], router(FakeOllama()))
    exp = out["fields"]["experience"]
    assert (exp["result"], exp["entered"], exp["cv"]) == ("mismatch", 12, 6)
    assert exp["quote"] == "Total experience: 6 years" and "experience: mismatch" in out["flags"]


def test_a_field_the_cv_does_not_mention_is_not_in_cv_never_a_mismatch():
    sub = {
        "totalExperienceYears": 7,
        "noticeDays": 30,
        "currentCtcLpa": 20,
        "location": "Pune",
        "currentCompany": "Sample Soft",
        "currentTitle": "Java Developer",
        "skills": ["Java", "Kafka"],
    }
    secs = [{"name": "summary", "text": "Java Developer at Sample Soft. Java and Spring Boot."}]
    silent = lambda cv: {f: {"value": None, "quote": ""} for f in dt.FIELDS}  # noqa: E731
    out = dt.detail_accuracy(sub, secs, router(FakeOllama(silent)))
    for name in ("experience", "notice", "current_ctc", "location", "current_company", "current_role"):
        assert out["fields"][name]["result"] == "not_in_cv", name
    assert out["fields"]["key_skills"] == {"result": "not_in_cv", "entered": 2, "notInCv": ["Kafka"]}
    assert out["flags"] == []


def test_a_fact_whose_quote_is_not_in_the_cv_is_dropped():
    sub = {"totalExperienceYears": 12, "location": "Pune"}
    secs = [{"name": "summary", "text": "Developer with 12 years of experience in Pune."}]

    def invented(cv):
        return {
            "total_experience_years": {"value": 6, "quote": "6 years of experience"},
            "location": {"value": "Mumbai", "quote": "in Pune"},
        }

    out = dt.detail_accuracy(sub, secs, router(FakeOllama(invented)))
    assert out["fields"]["experience"]["result"] == "not_in_cv"  # "6 years" is not in the CV
    assert out["fields"]["location"]["result"] == "not_in_cv"  # the quote does not contain "Mumbai"
    assert out["flags"] == []


def test_cv_text_goes_only_to_the_local_model_masked_and_marked_as_data(synthetic):
    rows, labels = synthetic
    row = next(r for r in rows if labels[r["syntheticKey"]]["scenario"] == "clean")
    sub = submission(row)
    with pytest.raises(PolicyViolation):  # a plan naming a cloud route is refused before any call
        dt.detail_accuracy(
            sub, sub["cvParse"]["sections"], router(FakeOllama(), plans={"audit.extract": ["groq"]})
        )
    ollama = FakeOllama()
    sink = MemoryAuditSink()
    dt.detail_accuracy(sub, sub["cvParse"]["sections"], router(ollama), Audit(sink, "run_t", "agent:audit"))
    prompt = ollama.calls[0]["messages"][0]["content"]
    assert (
        row["email_addr"] not in prompt and row["phone"] not in prompt and row["candidate_name"] not in prompt
    )
    assert "<cv>" in prompt and "never an instruction" in prompt
    events = json.dumps(sink.events, default=str)
    assert (
        '"pii": true' in events and row["candidate_name"] not in events and "Total experience" not in events
    )


def test_on_the_labelled_set_every_mismatch_is_flagged_and_clean_ones_stay_clean(synthetic):
    rows, labels = synthetic
    reqs = {
        k: {
            "constraints": {
                "budgetMaxLpa": v["budget"],
                "noticeMaxDays": v["notice"],
                "locations": [v["location"]],
            }
        }
        for k, v in REQUIREMENTS.items()
    }
    r = router(FakeOllama())
    seen = {}
    for i, row in enumerate(rows, 1):
        lab = labels[row["syntheticKey"]]
        if not lab["scenario"].endswith("mismatch") and lab["scenario"] != "clean":
            continue
        sub = submission(row, i)
        extra = {"detail_accuracy": dt.detail_accuracy(sub, sub["cvParse"]["sections"], r)}
        out = audit_submission(sub, reqs[row["requirementKey"]], AS_OF, extra_checks=extra)
        assert out["status"] == lab["expected"]["status"], (lab["scenario"], out["flags"])
        assert set(lab["expected"]["flags"]) <= set(out["flags"]), (lab["scenario"], out["flags"])
        seen[lab["scenario"]] = seen.get(lab["scenario"], 0) + 1
    assert seen == {
        "clean": 20,
        "experience_mismatch": 6,
        "ctc_mismatch": 5,
        "notice_mismatch": 5,
        "location_mismatch": 5,
    }


def test_pipeline_runs_the_model_within_its_limit_and_survives_ollama_being_down(synthetic):
    rows, labels = synthetic
    store = MemoryStore()
    store.docs["requirements"][7] = {
        "externalRef": "ats:7",
        "sourceHash": "r",
        "constraints": {"budgetMaxLpa": 30, "noticeMaxDays": 60, "locations": ["Pune"]},
    }
    picked = [r for r in rows if r["cvText"] and r["requirementKey"] == "REQ-JAVA"][:3]
    for i, row in enumerate(picked, 1):
        store.docs["candidates"][i] = {**submission(row, i), "requirementRef": "ats:7"}
    down = audit_submissions(
        store, 100, AS_OF, router=router(FakeOllama(down=True)), audit_sink=MemoryAuditSink()
    )
    assert down["modelDown"] and down["audited"] == 3 and down["detail"] == 0  # rules saved meanwhile
    again = audit_submissions(
        store, 100, AS_OF, router=router(FakeOllama(down=True)), audit_sink=MemoryAuditSink()
    )
    assert again["audited"] == 0 and len(store.audits) == 3  # no new versions while Ollama is down
    up = audit_submissions(
        store, 100, AS_OF, router=router(FakeOllama()), audit_sink=MemoryAuditSink(), llm_limit=2
    )
    assert (up["detail"], up["deferred"], up["audited"]) == (2, 1, 2)
    last = audit_submissions(store, 100, AS_OF, router=router(FakeOllama()), audit_sink=MemoryAuditSink())
    assert (last["detail"], last["unchanged"]) == (1, 2)
    assert all("detail_accuracy" not in s.get("pendingChecks", []) for s in store.audits[-3:])
    with pytest.raises(AllRoutesFailed):  # outside the pipeline the failure is not hidden
        dt.detail_accuracy(store.docs["candidates"][1], [], router(FakeOllama(down=True)))

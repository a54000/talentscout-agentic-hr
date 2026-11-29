"""Measure the Requirement agent on the 10 golden JDs with a real model (run on the Mac).

  cd services/agents
  export AGENTS_LOCAL_MODEL=llama3.1:8b AGENTS_LLM_PLAN_REQUIREMENT_ANALYSE=local
  python scripts/eval_requirement_agent.py

Synthetic JDs only, so a cloud plan is also allowed (set GROQ_API_KEY and leave the plan default).
Prints per JD: status, attempts, route, recall of the labelled must-haves, extra must-haves,
removed by the evidence check, and seconds; then the totals for the TS-E1-04 acceptance criteria.
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.requirement.agent import analyse  # noqa: E402
from app.llm.router import router_from_settings  # noqa: E402


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9/+#]", "", value.lower())


def hit(label: str, names: list[str]) -> bool:
    """Same matching as the model spike: one name contains the other ('REST' ~ 'REST API')."""
    a = norm(label)
    return any(a and norm(n) and (a in norm(n) or norm(n) in a) for n in names)


GOLDEN = json.loads(
    (Path(__file__).resolve().parent.parent / "tests" / "data" / "golden_jds.json").read_text()
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--jd", nargs="+", help="only these golden JDs, e.g. --jd JD-4 JD-7")
    args = parser.parse_args()
    router = router_from_settings()
    rows = []
    print("| JD | Status | Tries | Route | Recall | Extra | Removed | s |\n|---|---|---|---|---|---|---|---|")
    for jd in [j for j in GOLDEN if not args.jd or j["id"] in args.jd]:
        started = time.monotonic()
        out = analyse(jd["text"], router, ats_title=jd["title"])
        seconds = time.monotonic() - started
        got = [s.name for s in out.analysis.must_have] if out.analysis else []
        recall = sum(hit(m, got) for m in jd["must"]) / len(jd["must"])
        extra = sorted(g for g in got if not any(hit(m, [g]) for m in jd["must"]))
        rows.append((jd, out, recall))
        print(
            f"| {jd['id']} | {out.status} | {out.attempts} | {','.join(out.routes)} | {recall:.0%} | "
            f"{', '.join(extra) or '-'} | {', '.join(out.removed) or '-'} | {seconds:.1f} |"
        )
        for err in out.errors:  # why an attempt failed validation (synthetic JDs only)
            print(f"|   | ↳ {err[:300]} | | | | | | |")
    valid = sum(o.status == "analysed" for _, o, _ in rows)
    uc001 = next((r for j, _, r in rows if j["uc001"]), 1.0)
    print(
        f"\nSchema-valid: {valid}/{len(rows)} · mean recall {sum(r for *_, r in rows) / len(rows):.0%} "
        f"· UC-001 recall {uc001:.0%} (target 100%)"
    )
    return 0 if valid == len(rows) and uc001 == 1 else 1


if __name__ == "__main__":
    sys.exit(main())

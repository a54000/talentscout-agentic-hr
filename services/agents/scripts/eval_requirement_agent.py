"""Requirement agent on the 10 golden JDs (TS-E1-04, TS-E1-07). Synthetic JDs only.

On the Mac, with a real model (Ollama):
  cd services/agents
  export AGENTS_LOCAL_MODEL=llama3.1:8b AGENTS_LLM_PLAN_REQUIREMENT_ANALYSE=local
  python scripts/eval_requirement_agent.py                 # table + summary
  python scripts/eval_requirement_agent.py --record        # also save the replies for CI replay
  python scripts/eval_requirement_agent.py --check         # fail if worse than the baseline

Without a model (CI): replay the recorded replies through the current code:
  python scripts/eval_requirement_agent.py --replay --check
  python scripts/eval_requirement_agent.py --replay --write-baseline   # after an accepted change

Options: --jd JD-4 JD-7 to run a subset.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.requirement import golden  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.llm.router import router_from_settings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--jd", nargs="+", help="only these golden JDs, e.g. --jd JD-4 JD-7")
    parser.add_argument(
        "--record", action="store_true", help=f"save the replies to {golden.RECORDING_PATH.name}"
    )
    parser.add_argument("--replay", action="store_true", help="use the recorded replies instead of a model")
    parser.add_argument("--check", action="store_true", help="exit 1 if worse than the baseline (TS-E1-07)")
    parser.add_argument("--write-baseline", action="store_true", help="save this run as the new baseline")
    args = parser.parse_args()

    if args.replay:
        router = golden.ReplayRouter(json.loads(golden.RECORDING_PATH.read_text()))
        model = router.model
    else:
        model = get_settings().local_model
        router = golden.RecordingRouter(router_from_settings()) if args.record else router_from_settings()

    results = golden.run(router, args.jd)
    print("| JD | Status | Tries | Recall | Precision | Extra | Removed | s |")
    print("|---|---|---|---|---|---|---|---|")
    for r in results:
        print(
            f"| {r.id} | {r.status} | {r.attempts} | {r.recall:.0%} | {r.precision:.0%} | "
            f"{', '.join(r.extra) or '-'} | {', '.join(r.removed) or '-'} | {r.seconds} |"
        )
        for err in r.errors:  # why an attempt failed validation (synthetic JDs only)
            print(f"|   | ↳ {err[:300]} | | | | | | |")
    s = golden.summary(results)
    print(
        f"\nModel {model} · schema-valid {s['valid']}/{s['total']} · mean recall {s['recall']:.0%} · "
        f"mean precision {s['precision']:.0%} · UC-001 recall "
        f"{'n/a' if s['uc001_recall'] is None else format(s['uc001_recall'], '.0%')}"
    )

    if args.record:
        golden.RECORDING_PATH.write_text(
            json.dumps({"model": model, "replies": router.replies}, indent=1) + "\n"
        )
        print(f"Saved replies to {golden.RECORDING_PATH}")
    if args.write_baseline:
        golden.BASELINE_PATH.write_text(json.dumps({"model": model, **s}, indent=1) + "\n")
        print(f"Saved baseline to {golden.BASELINE_PATH}")
    if args.check:
        fails = golden.compare(results, json.loads(golden.BASELINE_PATH.read_text()))
        print("\n".join(f"GATE FAILED: {f}" for f in fails) or "Gate passed: at or above the baseline")
        return 1 if fails else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

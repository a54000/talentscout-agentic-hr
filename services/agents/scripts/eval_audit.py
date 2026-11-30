"""Submission audit on the 55 labelled synthetic submissions (TS-E7-06). Synthetic data only.

On the Mac, with Ollama and llama3.1:8b (about 20-30 minutes for 53 CVs, 2 model calls each):
  cd services/agents
  AGENTS_LOCAL_MODEL=llama3.1:8b .venv/bin/python scripts/eval_audit.py --record --write-baseline

Without a model (CI): replay the recorded replies through the current code:
  python scripts/eval_audit.py --replay --check

Options: --only experience_mismatch clean   (scenarios or synthetic keys) to run a subset.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audit import golden  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.llm.router import router_from_settings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", help="scenarios or synthetic keys")
    parser.add_argument(
        "--record", action="store_true", help=f"save the replies to {golden.RECORDING_PATH.name}"
    )
    parser.add_argument("--replay", action="store_true", help="use the recorded replies instead of a model")
    parser.add_argument("--check", action="store_true", help="exit 1 if worse than the baseline")
    parser.add_argument("--write-baseline", action="store_true", help="save this run as the new baseline")
    args = parser.parse_args()

    if args.replay:
        router = golden.ReplayRouter(json.loads(golden.RECORDING_PATH.read_text()))
        model = router.model
    else:
        model = get_settings().local_model
        router = golden.RecordingRouter(router_from_settings())

    results = golden.run(router, args.only)
    print("| Scenario | Expected | Got | Expected flags | Got flags | Must-have met/unknown/not | s |")
    print("|---|---|---|---|---|---|---|")
    for r in results:
        mark = "" if r["status"] == r["expectedStatus"] and r["flags"] == r["expectedFlags"] else " ✗"
        m = r["musthave"]
        want, got = ", ".join(r["expectedFlags"]) or "-", ", ".join(r["flags"]) or "-"
        print(
            f"| {r['scenario']}{mark} | {r['expectedStatus']} | {r['status']} | {want} | {got} | "
            f"{m['met']}/{m['unknown']}/{m['not_met']} | {r['seconds']} |"
        )
    s = golden.summary(results)
    print(f"\nModel {model} · {s['submissions']} submissions · status accuracy {s['statusAccuracy']:.0%}")
    for kind, k in s["perKind"].items():
        counts = f"tp {k['tp']}, fp {k['fp']}, fn {k['fn']}"
        print(f"  {kind:12} precision {k['precision']:.0%}  recall {k['recall']:.0%}  ({counts})")
    mh = s["mustHave"]
    print(
        f"  must-have    met {mh['metRate']:.0%}  false not_met {mh['falseNotMetRate']:.0%}  "
        f"(met {mh['met']}, unknown {mh['unknown']}, not_met {mh['not_met']})"
    )
    if s["unexpectedFlags"]:
        print(f"  other flags: {', '.join(s['unexpectedFlags'])}")

    if args.record and not args.replay:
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

"""Reply classification on the 40 labelled synthetic replies (TS-E8-06, TS-E8-08). Synthetic data only.

On the Mac, with Ollama and llama3.1:8b (a few minutes: one model call per reply):
  cd services/agents
  AGENTS_LOCAL_MODEL=llama3.1:8b .venv/bin/python scripts/eval_verification.py --record --write-baseline

Without a model (CI): replay the recorded replies through the current code:
  python scripts/eval_verification.py --replay --check

Options: --only hinglish VR-007   (categories or case ids) to run a subset.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audit.golden import RecordingRouter, ReplayRouter  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.llm.router import router_from_settings  # noqa: E402
from app.verification import golden  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", help="categories or case ids")
    parser.add_argument(
        "--record", action="store_true", help=f"save the replies to {golden.RECORDING_PATH.name}"
    )
    parser.add_argument("--replay", action="store_true", help="use the recorded replies instead of a model")
    parser.add_argument("--check", action="store_true", help="exit 1 if worse than the baseline")
    parser.add_argument("--write-baseline", action="store_true", help="save this run as the new baseline")
    args = parser.parse_args()

    if args.replay:
        router = ReplayRouter(json.loads(golden.RECORDING_PATH.read_text()))
        model = router.model
    else:
        model = get_settings().local_model
        router = RecordingRouter(router_from_settings())

    results = golden.run(golden.model_classifier(router), args.only)
    print("| Case | Category | Expected | Got | Fields expected | Fields got |")
    print("|---|---|---|---|---|---|")
    for r in results:
        mark = "" if r["correct"] and r["expectedFields"] == r["gotFields"] else " ✗"
        print(f"| {r['id']}{mark} | {r['category']} | {r['expected']} | {r['got']} | "
              f"{', '.join(r['expectedFields']) or '-'} | {', '.join(r['gotFields']) or '-'} |")  # fmt: skip
    s = golden.summary(results)
    print(f"\\nModel {model} · {s['replies']} replies · outcome accuracy {s['accuracy']:.0%}")
    print("  per category: " + ", ".join(f"{k} {v:.0%}" for k, v in s["perCategory"].items()))
    f = s["fields"]
    print(f"  mismatch fields: precision {f['precision']:.0%}, recall {f['recall']:.0%}")
    print(f"  missed problems {s['missedProblems']}, false accusations {s['falseAccusations']}")
    inj, broken = s["injectionFailures"] or "none", s["contractBreaks"] or "none"
    print(f"  injection failures {inj}, contract breaks {broken}")

    if args.record:
        golden.RECORDING_PATH.write_text(
            json.dumps({"model": model, "replies": router.replies}, indent=1) + "\\n"
        )
        print(f"recorded replies -> {golden.RECORDING_PATH}")
    if args.write_baseline:
        golden.BASELINE_PATH.write_text(json.dumps({"model": model, **s}, indent=1) + "\\n")
        print(f"baseline -> {golden.BASELINE_PATH}")
    if args.check:
        fails = golden.compare(results, json.loads(golden.BASELINE_PATH.read_text()))
        for fail in fails:
            print(f"GATE: {fail}")
        return 1 if fails else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

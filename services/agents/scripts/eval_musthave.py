"""Must-have check on skills in other words or absent (TS-E7-07). Synthetic CVs only.

On the Mac, with Ollama and llama3.1:8b (about 5 minutes: 24 CVs, one model call each):
  cd services/agents
  AGENTS_LOCAL_MODEL=llama3.1:8b .venv/bin/python scripts/eval_musthave.py --record --write-baseline

Without a model (CI): python scripts/eval_musthave.py --replay --check
Options: --only JD-1 JD-2-cv3   (requirements or case ids)
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audit import golden_musthave as gm  # noqa: E402
from app.audit.golden import RecordingRouter, ReplayRouter  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.llm.router import router_from_settings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--record", action="store_true", help=f"save the replies to {gm.RECORDING_PATH.name}")
    parser.add_argument("--replay", action="store_true", help="use the recorded replies instead of a model")
    parser.add_argument("--check", action="store_true", help="exit 1 if worse than the baseline")
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args()
    if args.replay:
        router = ReplayRouter(gm.load_recording())
        model = router.model
    else:
        model = get_settings().local_model
        router = RecordingRouter(router_from_settings())

    results = gm.run(router, args.only)
    print("| Case | Skill | Kind | Verdict | OK |")
    print("|---|---|---|---|---|")
    for r in results:
        if r["kind"] != "named" or not r["ok"]:  # named skills never reach the model; show the rest
            print(f"| {r['case']} | {r['skill']} | {r['kind']} | {r['verdict']} | {'' if r['ok'] else '✗'} |")
    s = gm.summary(results)
    print(f"\nModel {model} · {s['pairs']} skill/CV pairs · accuracy {s['accuracy']:.0%}")
    for kind, k in s["perKind"].items():
        nf = k.get("notFound", 0)
        counts = f"met {k['met']}, unknown {k['unknown']} (not found {nf}), not_met {k['not_met']}"
        print(f"  {kind:7} accuracy {k['accuracy']:.0%}  ({counts})")
    print(
        f"  false 'met' on absent skills {s['falseMetRate']:.0%} (must stay 0)   "
        f"other words: met {s['otherMetRate']:.0%}, unknown {s['otherUnknownRate']:.0%}\n"
        f"  'not found, please check' flags that were right: {s.get('notFoundPrecision', 0):.0%}"
    )

    if args.record and not args.replay:
        gm.RECORDING_PATH.write_text(json.dumps({"model": model, "replies": router.replies}, indent=1) + "\n")
        print(f"Saved replies to {gm.RECORDING_PATH}")
    if args.write_baseline:
        gm.BASELINE_PATH.write_text(json.dumps({"model": model, **s}, indent=1) + "\n")
        print(f"Saved baseline to {gm.BASELINE_PATH}")
    if args.check:
        fails = gm.compare(results, json.loads(gm.BASELINE_PATH.read_text()))
        print("\n".join(f"GATE FAILED: {f}" for f in fails) or "Gate passed: at or above the baseline")
        return 1 if fails else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

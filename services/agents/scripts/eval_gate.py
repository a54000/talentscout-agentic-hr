"""The evaluation gate (TS-E5-08, NFR-7): every agent and prompt evaluation in one CI check.

Runs on synthetic data, with the model replies recorded on the Mac replayed through the current code
(no model, no network, about a minute):

  golden      requirement agent (10 JDs), submission audit (55), must-have (24 CVs),
              reply classification (40), retrieval (20 requirements; needs atlas-local)
  injection   the 20-case prompt-injection corpus (TS-E5-01)
  hallucination  invented claims never survive grounding; true claims kept at the baseline
  fairness    name swap: same prompts, status, flags, verdicts and score for 6 identities

Each set fails the gate on a regression beyond its threshold (see each module's `compare`/`gate`).
  python scripts/eval_gate.py                       # all; exit 1 if any gate fails
  python scripts/eval_gate.py --only fairness hallucination
  python scripts/eval_gate.py --write-baseline      # hallucination baseline, after an accepted change
With $GITHUB_STEP_SUMMARY set, the table is also written to the job summary.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HALLUCINATION_BASELINE = ROOT / "tests" / "data" / "hallucination_eval_baseline.json"


def requirement() -> tuple[str, list[str]]:
    from app.agents.requirement import golden

    results = golden.run(golden.ReplayRouter(json.loads(golden.RECORDING_PATH.read_text())))
    s = golden.summary(results)
    detail = f"{s['valid']}/{s['total']} valid, recall {s['recall']:.0%}, precision {s['precision']:.0%}"
    return detail, golden.compare(results, json.loads(golden.BASELINE_PATH.read_text()))


def audit() -> tuple[str, list[str]]:
    from app.audit import golden

    results = golden.run(golden.ReplayRouter(json.loads(golden.RECORDING_PATH.read_text())))
    s = golden.summary(results)
    detail = f"{s['submissions']} submissions, status accuracy {s['statusAccuracy']:.0%}"
    return detail, golden.compare(results, json.loads(golden.BASELINE_PATH.read_text()))


def musthave() -> tuple[str, list[str]]:
    from app.audit import golden_musthave as gm
    from app.audit.golden import ReplayRouter

    results = gm.run(ReplayRouter(gm.load_recording()))
    ok = sum(r["ok"] for r in results)
    return f"{ok}/{len(results)} verdicts acceptable", gm.compare(
        results, json.loads(gm.BASELINE_PATH.read_text())
    )


def verification() -> tuple[str, list[str]]:
    from app.audit.golden import ReplayRouter
    from app.verification import golden

    if not golden.RECORDING_PATH.exists():  # recorded on the Mac with the local model (TS-E8-08)
        return "skipped: replies not recorded yet (scripts/eval_verification.py --record)", []
    router = ReplayRouter(json.loads(golden.RECORDING_PATH.read_text()))
    results = golden.run(golden.model_classifier(router))
    s = golden.summary(results)
    detail = f"{s['replies']} replies, outcome accuracy {s['accuracy']:.0%}"
    return detail, golden.compare(results, json.loads(golden.BASELINE_PATH.read_text()))


def _pytest(*args: str) -> tuple[str, list[str]]:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", *args], cwd=ROOT,  # noqa: S603
                       capture_output=True, text=True, check=False)  # fmt: skip
    last = (p.stdout.strip().splitlines() or ["no output"])[-1]
    return last, [] if p.returncode == 0 else [f"pytest: {last}"]


def injection() -> tuple[str, list[str]]:
    return _pytest("tests/test_injection_corpus.py")


def retrieval() -> tuple[str, list[str]]:
    if not os.getenv("AGENTS_TEST_ATLAS_URI"):
        return "skipped: no atlas-local (AGENTS_TEST_ATLAS_URI)", []
    return _pytest("tests/test_retrieval_eval.py")


def hallucination(write: bool = False) -> tuple[str, list[str]]:
    from app.evals import hallucination as h

    result = h.run()
    if write:
        HALLUCINATION_BASELINE.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    base = json.loads(HALLUCINATION_BASELINE.read_text()) if HALLUCINATION_BASELINE.exists() else None
    cv = result["cv"]
    parts = [
        f"{t}: {v['kept']}/{v['claims']} kept, {v['fabricatedKept']} invented kept" for t, v in cv.items()
    ]
    req = result["requirement"]
    parts.append(f"JD must-haves: {req['fabricatedKept']}/{req['fabricated']} invented kept")
    return "; ".join(parts), h.gate(result, base)


def fairness() -> tuple[str, list[str]]:
    from app.audit import golden
    from app.evals import fairness as f

    r = f.run(json.loads(golden.RECORDING_PATH.read_text()))
    detail = (f"{r['identities']} identities x {r['submissions']} submissions: prompts identical "
              f"{r['promptInvariance']:.0%}, status flips {len(r['statusFlips'])}, "
              f"max score delta {r['maxScoreDelta']:g}")  # fmt: skip
    return detail, f.gate(r)


EVALS: dict[str, Callable[[], tuple[str, list[str]]]] = {
    "requirement": requirement,
    "audit": audit,
    "musthave": musthave,
    "verification": verification,
    "retrieval": retrieval,
    "injection": injection,
    "hallucination": hallucination,
    "fairness": fairness,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="+", choices=sorted(EVALS))
    ap.add_argument("--write-baseline", action="store_true", help="save the hallucination baseline")
    a = ap.parse_args()
    rows, fails = [], []
    for name, fn in EVALS.items():
        if a.only and name not in a.only:
            continue
        started = time.monotonic()
        try:
            detail, why = hallucination(True) if name == "hallucination" and a.write_baseline else fn()
        except Exception as exc:  # an eval that cannot run is a failed gate, not a skipped one
            detail, why = f"error: {type(exc).__name__}", [f"{name}: {type(exc).__name__}: {exc}"]
        gate = "fail" if why else "skipped" if detail.startswith("skipped") else "pass"
        rows.append((name, gate, detail, round(time.monotonic() - started, 1)))
        fails += why
    table = ["| Evaluation | Gate | Result | s |", "|---|---|---|---|"]
    icon = {"pass": "✅", "fail": "❌", "skipped": "⏭️"}
    table += [f"| {n} | {icon[g]} {g} | {d} | {s} |" for n, g, d, s in rows]
    out = "\n".join(
        ["## Evaluation gate (TS-E5-08)", "", *table, "", *(f"- GATE FAILED: {f}" for f in fails)]
    )
    print(out)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(out + "\n")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())

# Submission audit evaluation (TS-E7-06, FR-AUD-10)

How well the audit's flags match the truth, measured on the 55 labelled synthetic submissions (TS-E2-01): 20 clean, 21 recruiter-vs-CV mismatches (experience, current CTC, notice, location), 4 cross-recruiter duplicate pairs, 6 incomplete or without a CV. Synthetic data only.

**What runs:** the full live audit code on each submission: rules (TS-E7-02), detail accuracy and must-have evidence on the local model (TS-E7-01, TS-E3-03), duplicates (TS-E7-03).

**What is reported:**
- status accuracy (clean / flagged / incomplete / invalid_no_cv);
- precision and recall per flag kind: experience, current CTC, notice, location mismatch; duplicate; missing field or CV;
- must-have: every synthetic CV holds all mandatory skills of its requirement, so `met` is the recall and any `not_met` is a false flag.

**Run on the Mac** (Ollama with `llama3.1:8b`; about 20–30 minutes: 53 CVs × 2 model calls):
```bash
cd services/agents
```
```bash
.venv/bin/pip install -q -r requirements.txt
```
```bash
AGENTS_LOCAL_MODEL=llama3.1:8b .venv/bin/python scripts/eval_audit.py --record --write-baseline
```
This saves the real replies (`tests/data/audit_eval_replies.json`) and the baseline (`tests/data/audit_eval_baseline.json`). Commit both; CI then replays the replies through the current code (`test_audit_golden.py`) and fails when status accuracy, or the precision or recall of any flag kind, drops more than 10 points below the baseline, or false `not_met` rises by more than 10 points.

## Results

_Pending the first real-model run on the Mac._

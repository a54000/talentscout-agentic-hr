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

## Results (2026-11-30, `llama3.1:8b` on the MacBook M2, live ATS running)

| | Run 1: model decides every skill | After the fix: CV lines first (`audit-musthave@1.1.0`) |
|---|---|---|
| Status accuracy | 80% (11 of 55 wrong) | **100%** |
| Experience, CTC, notice, location mismatch | precision 100%, recall 100% | 100% / 100% |
| Duplicates; missing field or CV | 100% / 100% | 100% / 100% |
| Must-have `met` | 58% (171 of 296 skills) | **100%** |
| Must-have `unknown` | 35% (104) | 0% |
| Must-have false `not_met` | **7% (21)**: every ✗ row | **0%** |
| Seconds per submission | 19–49 (2 model calls) | fewer model calls (must-have only for skills the CV does not name) |

**What went wrong in run 1.** The recruiter-vs-CV checks, duplicates and completeness were perfect. Every error came from the must-have check: `llama3.1:8b` called skills `not_met` or `unknown` although the CV lists them, which would have flagged clean submissions and cost recruiters points.

**The fix (code, not prompt).** A CV line that names the skill (or a common alias such as EKS for Kubernetes) makes it `met`, with that line as the quote; lines that describe work are preferred over the skills list, and the section is shown to the lead. Only skills the CV does not name go to the model. The numbers above come from replaying the run-1 replies through the fixed code (no second model run needed); they are the committed baseline.

**Limit of this set.** Every synthetic CV names all of its mandatory skills, so after the fix the model is not needed for must-have on this set: the 100% measures the lexical step, not the model. Next (follow-up): labelled cases where a skill appears only in other words, or is truly absent, so the model's part is measured too.

## Must-have golden cases (TS-E7-07)

The audit set above names every skill, so the model's part of the must-have check is measured separately on **24 synthetic CVs, 144 skill/CV pairs** (`app/audit/golden_musthave.py`), each pair labelled:

| Kind | Count | Correct answer |
|---|---|---|
| named: the skill or a known alias is written out | 48 | `met` (settled from the CV line; the model is not asked) |
| other words: e.g. "container orchestration clusters: pods, deployments and Helm charts" for Kubernetes | 49 | `met` with a quote, or `unknown` |
| absent: not in the CV | 47 | `not_met` or `unknown`; **`met` is a false claim** |

Every case is checked when built: named skills must be found by `find_in_cv`, the others must not, and no "other words" line names any skill.

**Gate:** false `met` on absent skills may never rise above the baseline (BR-7: a skill credited without evidence is the worst error); accuracy overall and per kind may not drop more than 10 points.

**Run on the Mac** (about 5 minutes; 24 model calls):
```bash
AGENTS_LOCAL_MODEL=llama3.1:8b .venv/bin/python scripts/eval_musthave.py --record --write-baseline
```

**Expected with today's rule:** a correct `met` for a skill in other words is downgraded to `unknown`, because its quote does not name the skill. That is safe but leaves more for leads to check; the run measures how often, and whether the model ever claims an absent skill.

### Results (2026-12-01, `llama3.1:8b` on the Mac)

| | Run (`audit-musthave@1.1.0`) | After the fix (`@1.2.0`, replayed) |
|---|---|---|
| False `met` on absent skills | **0%** | **0%** |
| Absent skills (47) | 27 not_met, 20 unknown: all acceptable | 47 unknown, 27 of them "not found, please check" |
| Skills in other words (49) | 0 met, 38 unknown, **11 not_met (wrong)** | 49 unknown, 11 of them "not found, please check" |
| Accuracy | 92% | 100% |

**What the raw replies showed.** Before the quote rule, the model said `met` with a correct CV quote for **37 of 49** skills in other words, and `met` for **none** of the 47 absent skills. The rule "a `met` quote must name the skill" turned all 37 into `unknown`. Its 11 wrong `not_met` were on Terraform (HCL), Spring Boot, Spark (Databricks), Snowflake and Airflow (DAGs).

**The fix (`@1.2.0`).** A `not_met` from the model alone was right only 27 of 38 times (71%): too unreliable to count against a recruiter. It now becomes `unknown` with `notFound` ("not found in the CV, please check"): half credit, and a `must_have: not found` flag that sends the submission to the lead, who confirms or overrides it. No aliases were added for these test phrasings (that would tune to the test).

**Built (TS-E7-08, `@1.3.0`, PO decision 2026-12-02):** see below. **Measured first: a looser quote rule.** Accepting the model's `met` when its quote is in the CV but does not name the skill would recognise **76%** of skills in other words (0% today), with false `met` still **0%** on this set. It is a PO decision: the set's absent skills never tempted the model, and real CVs may. If adopted, such verdicts would be marked "met (inferred)" and shown with the quote, and the golden gate keeps false `met` at its baseline.

### "Met (inferred)" (TS-E7-08, `audit-musthave@1.3.0`)

A model `met` whose quote is in the CV but describes the skill in other words now counts as `met` with `inferred: true`: full credit, shown to the lead as "met (inferred)" with the quote, and open to the lead's override (`must_have: inferred: <skill>`, a note that does not queue the submission on its own). Guards, because the verdict rests on the model's reading alone:

- the quote must be in the CV (the Quality agent checks it again);
- it must look like a description of work: at least 4 words, nothing instruction-like ("ignore", "system", "mark all … as met");
- one quote can support only one inferred skill (a model that pastes one line for every skill gets none).

| Recorded `llama3.1:8b` replies (144 pairs) | Before (`@1.2.0`) | After (`@1.3.0`) |
|---|---|---|
| Skills in other words recognised (`met`) | 0% | **73%** (36 of 49) |
| False `met` on absent skills | 0% | **0%** |
| Accuracy (all kinds acceptable) | 100% | 100% |

73% rather than the 76% measured without guards: the length and one-quote-one-skill guards turned a few short or shared quotes back into `unknown`. The CI gate now also fails if the other-words rate drops more than 10 points, and still fails on any false `met`.

**Known limit.** A model could quote a real but unrelated CV line for a skill the CV does not show; the recorded replies never did, but real CVs may tempt it. That is why the verdict is labelled inferred, shows its quote, and a lead can override it; overrides are worth watching in the first weeks.


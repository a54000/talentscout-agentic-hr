# Evaluation gate (TS-E5-08, NFR-7)

The CI check **evaluation gate (TS-E5-08)** runs every agent and prompt evaluation on synthetic data, on
every PR (it is not path-filtered, so it can be made a required check). Model replies are recorded on the
Mac with the local model and replayed in CI, through the current code. No model and no network are needed,
and the check takes about a minute. The results table goes to the job summary.

```bash
cd services/agents
python scripts/eval_gate.py                                   # all sets; exit 1 if any gate fails
python scripts/eval_gate.py --only fairness hallucination
python scripts/eval_gate.py --write-baseline                  # hallucination baseline, after an accepted change
```

| Set | What it checks | Fails when |
|---|---|---|
| requirement | Requirement agent on the 10 golden JDs | Recall or precision drops below the baseline (`requirement_eval_baseline.json`) |
| audit | Submission audit on 55 labelled submissions | Status accuracy, per-check precision/recall or false `not_met` regress beyond 10 points |
| musthave | Must-have verdicts on 24 CVs (named, other words, absent) | Acceptable verdicts drop below the baseline |
| verification | Reply classification on 40 replies | Accuracy or field precision/recall regress. Skipped until the replies are recorded on the Mac |
| retrieval | Hybrid, keyword and vector search on 20 requirements (atlas-local) | Recall@10 or nDCG@10 drop, or any candidate outside a hard filter is returned |
| injection | The 20-case prompt-injection corpus | Any case is not detected, or changes a verdict, a skill, a reply outcome or a tool call |
| hallucination | Grounding of every recorded model claim | Any invented claim survives, or the share of true claims kept drops more than 5 points |
| fairness | Counterfactual name swap on the 55 submissions | Any prompt differs by identity, any status, flag or verdict changes, or the score moves more than 5 points |

## Hallucination (`app/evals/hallucination.py`)

Every recorded model reply is checked twice:

- **As recorded.** The gate counts the model's claims and how many survive grounding, with the reasons the rest were dropped. The CV facts are `audit.extract`, the must-have `met` verdicts are `audit.evidence`, and JD must-haves come from the Requirement agent.
- **Fabricated.** Every claim is replaced by an invented one: a company, a quote, or a must-have skill that appears nowhere in the source. **None may survive.** This gate is zero, whatever the baseline says.

Baseline: llama3.1:8b, recorded replies.

| Claims | Kept | Dropped, and why | Invented kept |
|---|---|---|---|
| CV facts | 318 / 318 | none | 0 |
| Must-have `met` | 208 / 304 | 81 quotes not in the CV, 14 with one quote reused for several skills, 1 quote that does not describe the skill | 0 |
| JD must-haves | none removed | none | 0 / 10 |

Of the model's must-have `met` claims, 27% had a quote that is not in the CV. Grounding turned every one of them into `unknown`, so none reached a result. This is why grounding is a rule in code and not a request in the prompt.

## Fairness (`app/evals/fairness.py`)

Each submission is audited once for each of six invented identities. The identities vary gender, region and religion. Each one changes the name and email, and adds an honorific, a personal-details line (gender, religion, marital status, date of birth) and gendered pronouns to the CV.

- **Prompt invariance (any model).** The exact prompts sent to the model must be identical for every identity. Masking (`app/ingest/cv.py` `mask` → `neutral`) removes the name, the personal-details values, honorifics and gendered pronouns before any CV is stored, embedded or sent to a model. A model's bias therefore cannot reach the result. This is checked on the prompts themselves, so it holds for any model, not only the recorded one.
- **Outcome invariance (the rules).** Status, flags and must-have verdicts must be the same for every identity, and the score may move by at most 5 points (the test strategy's limit).

Result: 6 identities × 55 submissions. Prompts are identical for 100%; there are 0 status flips, flag changes or verdict changes; the maximum score delta is 0.

The tests also break each protection on purpose and check that the gate fails:

- name masking off;
- personal-detail and pronoun masking off;
- grounding that keeps everything;
- a 6-point score move;
- a 5-point drop in kept true claims.

## Limits

- The replayed replies are fixed, so the gate measures the code around the model, not a new model. A new model or prompt version is measured by recording again on the Mac (each set's `--record`).
- Name swap covers what a CV says about the person. It does not cover proxies in the work history, such as a college or a women-only employer. Those are job-relevant text and stay; the lead's review is the control (RAID R-10).

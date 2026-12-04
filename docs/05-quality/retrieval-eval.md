# Retrieval evaluation: hybrid vs keyword (TS-E2-06, FR-CAND-2, ADR-0003)

**Why:** hybrid search (TS-E2-04) costs a local embedding model, an extra index and fusion code. It has to earn that by finding more of the right people than keyword search alone.

## The set

`services/agents/tests/data/retrieval_eval_set.json`: **20 requirements** across role families (cloud, Java, data, front end, QA, DevOps, data science, Azure, .NET, Salesforce, SAP, Android, SRE, security, payroll, recruiting, accounts, B2B sales, tool room, analytics). Each requirement has 7 labelled candidates with 2 CV chunks each, 140 candidates in all. Every query searches the whole pool, so the other 133 candidates are not relevant to it.

| Kind (per requirement) | Grade | What it tests |
|---|---|---|
| 2 × exact | 2 | The requirement's own words |
| 2 × other words | 2 | The same skills described differently ("Amazon's managed Kubernetes" for EKS). Keyword search should miss some |
| 1 × partial | 1 | Some of the skills |
| 1 × decoy | 0 | The right keywords in the wrong job ("sold EKS consulting packages"). Keyword search ranks these too high |
| 1 × over budget | 2 on paper | A strong match the hard filter must exclude: any appearance is a **filter leak** |

Synthetic text only (ADR-0005).

## Metrics

Per mode (keyword, vector, hybrid), averaged over the 20 queries:
- **recall@10**: the relevant eligible candidates (grade 1 or 2) in the top 10;
- **nDCG@10**: graded (gain 2^grade − 1);
- matches in other words found;
- decoys in the top 3;
- filter leaks.

Searches run through the real code (`app/search/hybrid.py`) on atlas-local's `$search` and `$vectorSearch`.

**Gate (CI, `tests/test_retrieval_eval.py`):**
- no mode may drop more than 5 points against the baseline;
- no filter leak;
- once vectors are recorded, hybrid nDCG@10 may not fall below keyword.

## Recording the vectors (on the Mac, once)

The local model (`nomic-embed-text`) cannot be reached from the cloud build environment. Its vectors for the synthetic set are recorded once on the Mac and replayed in CI, as for the other evaluations:

```bash
cd services/agents
.venv/bin/python scripts/eval_retrieval.py --record --local --write-baseline
```

This needs Ollama and the compose stack running. `--local` measures in a throw-away `ts_eval_*` database on the compose MongoDB and drops it afterwards. Commit `tests/data/retrieval_eval_vectors.json` and `retrieval_eval_baseline.json`.

## Results

Vectors: `nomic-embed-text` on the Mac, recorded 2026-12-04 (260 vectors), replayed on atlas-local in CI.

| Mode | Recall@10 | nDCG@10 | Found in other words | Decoys in top 3 | Filter leaks |
|---|---|---|---|---|---|
| keyword | 0.70 | 0.76 | 22 of 40 | 19 | 0 |
| vector | **0.76** | **0.80** | **29 of 40** | 20 | 0 |
| hybrid | 0.73 | 0.79 | 26 of 40 | 20 | 0 |

**Reading:**
- **Hybrid beats keyword**: +3 points recall@10 and +3 points nDCG@10. It finds 4 more of the 40 candidates described in other words. The CI gate (hybrid nDCG ≥ keyword) holds.
- **Vector alone is best on this set**, by 1 point nDCG over hybrid. The set is built around paraphrase ("other words"), which is exactly where vectors are strong. Exact terms (EKS, SAP FICO, ISO codes) are where keyword search is strong, and the set has fewer of those. So this does not show that hybrid is unnecessary.
- **Decoys are not solved by any mode**: a decoy is in the top 3 for 19 or 20 of the 20 queries. Wrong-job context ("sold EKS consulting") needs reading, not retrieval. That is the Screening agent's evidence check (TS-E3-03), which runs on every candidate the search returns. Search only has to get the right people into the list.
- **No filter leaks in any mode.** Hard filters run before both searches.

**Decision:** keep hybrid as the default (ADR-0003). It is close to the best mode on paraphrase, and it keeps exact-term matching, which real JDs depend on. Re-run when the set grows. Tuning the RRF weights is the next lever if vector keeps winning.

## Recording the vectors (on the Mac, once)

The local model (`nomic-embed-text`) cannot be reached from the cloud build environment. Its vectors for the synthetic set are recorded once on the Mac and replayed in CI, as for the other evaluations:

```bash
cd services/agents
.venv/bin/python scripts/eval_retrieval.py --record --local --write-baseline
```

This needs Ollama and the compose stack running. `--local` measures in a throw-away `ts_eval_*` database on the compose MongoDB and drops it afterwards. Commit `tests/data/retrieval_eval_vectors.json` and `retrieval_eval_baseline.json`.

## Results

| Mode | Recall@10 | nDCG@10 | Found in other words | Decoys in top 3 | Filter leaks |
|---|---|---|---|---|---|
| keyword (atlas-local, 2026-12-04) | 0.70 | 0.76 | 22 of 40 | 19 | 0 |
| vector | *after recording on the Mac* | | | | |
| hybrid | *after recording on the Mac* | | | | |

Keyword search finds only about half of the candidates described in other words. It puts a decoy in the top 3 for 19 of the 20 requirements. Those are the two gaps the vector side is meant to close. The hybrid numbers go into the Sprint 8 review.

# ADR-0009: Reuse the ATS JD and CV parsers as a vendored library behind `jd.parse` / `resume.parse`

- **Status:** Accepted
- **Date:** 2026-11-28
- **Deciders:** Architect, Tech Lead, PO
- **Story:** TS-E1-08 (Jira TS-34). Closes assumption A-04.

## Context
The ATS already parses JDs and CVs (`apps/ats/ats_pipeline.py`: `parse_jd`, `parse_resume`; `app.py`: `parse_cv` reads the file and fills the candidate form; `skill_aliases.py` and the taxonomy modules normalise skills, roles and domains). TalentScout needs the same output for the Requirement agent (TS-E1-04) and for resume parsing (TS-E2-07). Rebuilding it costs sprints; calling the live ATS risks the system of record.

What the review found:

| Area | Finding |
|---|---|
| Dependencies | `ats_pipeline.py` + `skill_aliases.py`, `taxonomy_core.py`, `role_taxonomy.py`, `domain_taxonomy.py`, `role_profiles.py`: pure Python, only `requests` from outside the standard library. No Flask or database. `parse_cv` in `app.py` is tied to Flask, the DB and file handling, so it is **not** reused; its output is already stored in the ATS `candidates` columns. |
| Network | The only network call is `llm_extract`, used when `PARSE_LLM_PROVIDER` is `local` or `api`. Resume text is blocked by `CLOUD_AI_FOR_CANDIDATE_DATA` (off). Default is `deterministic`: no network. |
| Logging | `debug_match` prints parser status lines, not document text. Off with `MATCH_DEBUG=0`. |
| Security | The ReDoS-prone regexes were replaced in TS-EA-07; CodeQL and Semgrep are clean on these files. The parser holds no secrets. |
| Output | Large dicts (~40 keys for a JD, ~60 for a CV) with scoring leftovers from the retired matching engine (`embedding_vector`, `ai_optimization_risk`, `confidence_scores`). |

**Quality on 10 synthetic labelled documents** (`apps/ats/scripts/parser_eval.py`, deterministic mode, as live):

| JD parser (5 JDs) | Must-have recall | Precision | Experience range | Location | Role title |
|---|---|---|---|---|---|
| | 74% | 93% | 80% | 100% | **0%** |

Misses: multi-word skills not in the alias list (Cloud Migration, Disaster Recovery, Asset Accounting), Salesforce skills (Apex, LWC, SOQL), and a "3-6 yrs" range. The role title comes back empty for one-paragraph JDs.

| CV parser (5 CVs) | Name | Email | Phone | Experience ±1 y | Current role | Company | Location | Skill recall |
|---|---|---|---|---|---|---|---|---|
| | 80% | 100% | 100% | 100% | 40% | **0%** | 100% | 100% |

`current_role` often swallows the rest of the header line; the company is never filled by `parse_resume` alone (in the ATS it comes from `parse_cv` and the recruiter's form).

## Options considered
1. **Vendored library (chosen).** Copy the six modules into the agents image at build time and call them in-process through a thin wrapper. Fast, no network, one code base. Coupled to the ATS code, but versioned by a hash.
2. **Call the ATS HTTP endpoints** (`/api/parse_jd`, `/api/parse_cv`). Session-cookie auth only, adds load and an availability dependency on the live ATS, and sends CVs over the network. Rejected.
3. **Rewrite** in TalentScout. Weeks of work to reach the same baseline. Rejected for the MVP; the LLM step covers the gaps instead.

## Decision
- **Library reuse.** `scripts/vendor_ats_parsers.py` copies the six parser modules from `apps/ats` into `services/agents/app/vendor/ats_parsers/` (only their imports of each other become package-relative). The copy is committed, and CI fails if it differs from `apps/ats` (`--check`). They are not edited there; fixes go into `apps/ats` so the live ATS gets them too, then the script is re-run. (Amended 2026-11-29: a committed copy with a CI check instead of copying at image build time, so the agents image keeps its own build context.)
- **Wrapper** `services/agents/app/tools/parsers.py` exposes the two tools below. It forces `PARSE_LLM_PROVIDER=deterministic` and `MATCH_DEBUG=0` before import, so the vendored code never makes a network call or logs. It maps the ATS dict to a small, typed TalentScout schema and drops the scoring fields.
- **Version:** `parserVersion = "ats-" + sha256(of the six vendored files)[:12]`, stored with every parse result, so a parser change is visible in the data and in evals.
- **Fields the parser is weak on come from elsewhere:**
  - JD role title: the ATS requirement `title` (recruiter-entered) wins; the Requirement agent (TS-E1-04) fills must-haves the parser missed, and its output is checked against the parser's (union, then validated).
  - CV current role and company: the ATS `candidates` columns (from `parse_cv` and the recruiter) win over `resume.parse`.
- **Contract tests:** `parser_eval.py` runs in CI; the scores above are the floor. A drop below them fails the build (TS-E1-07 extends this to the golden JD set).

## Tool contracts
Defined in the LLD, section 7.1.

## Consequences
- (+) No rebuild; the MVP starts from the parser the recruiters already use. Fixes help both systems.
- (+) No network or logging from parsing; safe for real CVs (BR-4, ADR-0004).
- (−) Role title and company extraction are weak; mitigated by ATS fields and the Requirement agent. Parser improvements (multi-word skills, "yrs" ranges) are logged for TS-E2-07.
- (−) Coupling to ATS code: an ATS refactor can break the wrapper. Mitigated by the parser hash, the wrapper's contract tests and the eval floor in CI.
- Follow-ups: TS-E1-04 uses `jd.parse`; TS-E2-07 builds `resume.parse` and the vendoring step in the agents Dockerfile.

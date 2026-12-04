# Sprint 8 plan: pool search, the sourcing agent, replanning and AI safety

| | |
|---|---|
| **Planned dates** | 2027-03-29 → 2027-04-09 (about 15 weeks ahead: work can start now; dates unchanged) |
| **Goal** | Hybrid search over the ATS pool, measured to beat keyword search. A Sourcing agent that finds candidates through tools. The UC-001 bottleneck replan and escalation working end to end. Prompt-injection defence and tracing in place. |
| **Points** | 30 committed. Sprint 7 delivered 36 |
| **Why this sprint matters** | UC-001 is the agentic heart of TalentScout: a goal goes in and a shortlist the recruiter approves comes out. Until now the Sourcing step only read memory (TS-E4-05). This sprint makes it find people. |

## Stories, in order

| # | Story | Jira | Pts | Notes |
|---|---|---|---|---|
| 1 | TS-E2-04 Hybrid search with RRF and filters | TS-39 | 5 | Vector + keyword (Atlas indexes from TS-E2-03) fused with RRF. Hard filters for budget, notice, location and experience go *inside* the query, so a candidate outside them never ranks. `candidates.search_hybrid` stops being `not_available` |
| 2 | TS-E2-06 Retrieval evaluation | TS-41 | 4 | Synthetic pool with labelled relevant candidates per requirement; recall@k and nDCG for keyword vs hybrid; a CI gate like the audit's |
| 3 | TS-E2-05 Sourcing agent with tool calling | TS-40 | 5 | Builds queries from the brief, the feedback memory and the funnel; calls tools only through MCP with its own scopes; reports qualified counts |
| 4 | TS-E3-02 Bottleneck diagnosis and replanning | TS-43 | 8 | Replaces the placeholder replan. It names the bottleneck (too few found, budget, notice, location, skills), picks a strategy that never relaxes a frozen constraint (BR-2), and escalates with the numbers after 3 replans |
| 5 | TS-E5-01 Prompt-injection defence | TS-53 | 5 | One shared layer for every untrusted text (JD, CV, reply, feedback): fencing, an instruction detector and output grounding. An injection test set gates CI |
| 6 | TS-E5-03 Langfuse tracing and prompt versioning | TS-55 | 3 | Spans per node and tool; prompt versions. **Masked before sending**: Langfuse Cloud is a processor, so traces carry ids, counts and timings, never candidate text. Needs the Langfuse keys (TS-E0-07) |

## How the main stories will be built

- **Search (TS-E2-04, TS-E2-06): measure, then tune.**
  - The evaluation set is synthetic (ADR-0005).
  - Hybrid has to beat keyword on recall@20 before the Sourcing agent uses it.
  - Embeddings stay local (`cv.embed`), and so does the query embedding.
- **Sourcing agent (TS-E2-05):**
  - Its scopes are `requirements:read`, `candidates:read` and `memory:read`.
  - It cannot write anything; only the supervisor writes, and only after an approval (BR-5).
- **Replanning (TS-E3-02):**
  - The diagnosis is deterministic: rules over the funnel and search counts.
  - The model only words the explanation.
  - A test proves no strategy changes the frozen constraints. The fingerprint check from TS-E3-01 already escalates if one tries.

## Risks and decisions

| Risk or decision | Mitigation |
|---|---|
| Atlas free tier (512 MB) is too small for every chunk's embedding (R-04) | The pilot subset goes to Atlas; the full pool stays on `atlas-local` on the Mac. Search code is the same for both |
| Langfuse keys not created yet | TS-E5-03 is last. Without keys, tracing stays off and nothing else changes |
| Tracing to a cloud service could leak candidate data | Allow-list of fields (ids, counts, timings, prompt versions), not a block-list; a test sends a synthetic CV through a run and checks no text reaches the exporter |
| Hybrid may not beat keyword on a small pool | Then the agent uses keyword search with filters, and the result is recorded honestly in the evaluation report |

## What is needed from you (PO) before or during Sprint 8

1. Langfuse keys (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`) via `ops/dev/env_add.sh`, before TS-E5-03.
2. Still open from Sprint 7: the verification mailbox, the classifier baseline on the Mac, the DPDP sign-off, logins, the recruiter baseline (TS-E0-08).

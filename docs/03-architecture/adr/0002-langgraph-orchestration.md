# ADR-0002: LangGraph as the single orchestration framework

- **Status:** Accepted
- **Date:** 2026-11-27

## Context
We need stateful multi-agent orchestration with conditional routing, human interrupts, checkpointing and resume. Candidates: LangGraph, OpenAI Agents SDK, Microsoft Agent Framework, CrewAI.

## Decision
LangGraph (MIT, self-hosted, no paid platform). Use one framework only. Interoperability with agents built in other frameworks comes via **A2A** in Sprint 6, not by mixing frameworks inside one service.

## Consequences
- (+) Explicit graphs are easy to explain, test and draw in interviews.
- (+) The MongoDB checkpointer keeps state in our single database.
- (−) There is a learning curve.
- Not chosen: OpenAI Agents SDK, Microsoft Agent Framework, CrewAI. They are revisited only if a concrete need appears (principle: no unnecessary frameworks).

## Addendum (2026-12-02, TS-E3-06): where checkpoints live

Runs pause at the approval gate with `interrupt()` and may wait hours for a recruiter, so checkpoints must survive restarts. Options:
- **`langgraph-checkpoint-mongodb`**: keeps everything in MongoDB, but requires `langchain-mongodb`, which pulls in `langchain`, `langchain-classic`, text splitters and `numpy`, a large dependency surface for what is only state storage.
- **`langgraph-checkpoint-sqlite`** (MIT; `aiosqlite`, `sqlite-vec`): a single file on the agents volume (`agents-checkpoints`, `AGENTS_CHECKPOINT_DB`).

**Decision:** SQLite for checkpoints only. MongoDB stays the system of record for runs (`runs`), approvals (`approvals`) and audit events. Revisit if the agents service ever runs as more than one instance (a shared checkpoint store would then be needed).

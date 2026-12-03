"""ATS connector (TS-EA-08): sync ATS candidates and requirements into TalentScout, read-only.

  python -m app.connector.sync            # run every AGENTS_CONNECTOR_INTERVAL_SECONDS (default 300)
  python -m app.connector.sync --once     # one run, prints the stats

Each run: fingerprint every ATS row, upsert new and changed rows, delete rows gone from the ATS
(with their resume chunks). A run that would delete most of TalentScout's copy is refused: that
points at a wrong or empty database, not at recruiters deleting candidates. After checking
the ATS, run once with --allow-mass-delete to accept it.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import Any

from app.connector.mapping import candidate_doc, requirement_doc, team_member_doc
from app.connector.store import Store

log = logging.getLogger("ats-connector")
MAPPERS = {"candidates": candidate_doc, "requirements": requirement_doc, "team_members": team_member_doc}
MASS_DELETE_MIN = 20  # below this many deletes, never refuse
MASS_DELETE_SHARE = 0.5
# Touched after every successful sync; the container health check reads its age (docker-compose.yml).
HEARTBEAT = os.getenv("AGENTS_CONNECTOR_HEARTBEAT", "/tmp/ats-connector.ok")  # noqa: S108 - container-local file


class MassDeleteRefused(RuntimeError):
    pass


def cv_available(cv: dict[str, Any], uploads_dir: str | None) -> bool | None:
    """Whether the CV file is on the ATS uploads volume (mounted read-only). None if not mounted."""
    from app.ingest.cv import locate

    if not uploads_dir:
        return None
    return locate(cv, uploads_dir)[0] is not None


def sync_table(
    source: Any, store: Store, table: str, uploads_dir: str | None = None, allow_mass_delete: bool = False
) -> dict[str, Any]:
    ats = source.fingerprints(table)
    ours = store.hashes(table)
    changed = [i for i, h in ats.items() if ours.get(i) != h]
    gone = [i for i in ours if i not in ats]
    if not allow_mass_delete and len(gone) >= MASS_DELETE_MIN and len(gone) > MASS_DELETE_SHARE * len(ours):
        raise MassDeleteRefused(
            f"{table}: {len(gone)} of {len(ours)} records would be deleted; refusing "
            "(wrong or empty ATS database?)"
        )
    created = sum(1 for i in changed if i not in ours)
    erased = store.erasures() if table == "candidates" else {}
    suppressed = 0
    for row in source.fetch(table, changed):
        doc = MAPPERS[table](row, row.pop("_hash"))
        if table == "candidates":
            from app.privacy.dpdp import may_import, retention_until

            # TS-E5-10: an erased candidate is not copied again (a retention purge: only after new activity).
            if not may_import(erased.get(doc["externalRef"]), doc["sourceHash"]):
                suppressed += 1
                continue
            doc["retentionUntil"] = retention_until(doc)
            if doc["cv"]:
                doc["cv"]["available"] = cv_available(doc["cv"], uploads_dir)
        store.upsert(table, doc)
    deleted = store.delete(table, gone)
    return {
        "atsRows": len(ats),
        "created": created,
        "updated": len(changed) - created,
        "deleted": deleted,
        "missingColumns": source.missing_columns(table),
        **({"erasedNotCopied": suppressed} if suppressed else {}),
    }


def sync_once(
    source: Any, store: Store, uploads_dir: str | None = None, allow_mass_delete: bool = False
) -> dict[str, Any]:
    started = time.monotonic()
    stats: dict[str, Any] = {"ok": True}
    try:
        # TS-E7-09: the team (names of sourcers) is optional: until the PO re-applies the reader
        # grants, the role cannot read it and audits name sourcers by id only.
        try:
            stats["team_members"] = sync_table(source, store, "team_members", None, allow_mass_delete)
        except RuntimeError as exc:
            if "not readable" not in str(exc):
                raise
            stats["team_members"] = {
                "skipped": "not readable by the reader role (re-run talentscout_reader.sql)"
            }
        # Requirements first, so candidates never point at a requirement TalentScout does not have yet.
        for table in ("requirements", "candidates"):
            stats[table] = sync_table(source, store, table, uploads_dir, allow_mass_delete)
    except Exception as exc:  # recorded, then the loop tries again next interval
        stats.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
    stats["seconds"] = round(time.monotonic() - started, 2)
    store.save_run(stats)
    return stats


def parse_cvs(store: Store, uploads_dir: str | None, limit: int) -> dict[str, Any]:
    """TS-E2-07: parse up to `limit` CVs that are new or changed. Counts only in the result."""
    from app.ingest.cv import needs_parse, parse_candidate

    pending = [d for d in store.candidates_with_cv() if needs_parse(d)]
    counts: dict[str, int] = {"pending": len(pending), "parsed": 0, "needs_review": 0, "not_available": 0}
    reasons: dict[str, int] = {}
    for doc in pending[:limit]:
        result = parse_candidate(doc, uploads_dir)
        store.save_cv_parse(doc["atsId"], result)
        counts[result["status"]] += 1
        if result.get("reason"):
            reasons[result["reason"]] = reasons.get(result["reason"], 0) + 1
    counts["remaining"] = max(0, len(pending) - limit)
    return {**counts, "reasons": reasons}


def log_audit(store: Store, limit: int, router: Any = None, llm_limit: int = 20, sink: Any = None) -> None:
    """TS-E7-04/E7-01: audit new or changed submissions. Counts only in the log; never stops the sync."""
    from app.audit.pipeline import audit_submissions

    try:
        stats = audit_submissions(store, limit, router=router if sink else None, llm_limit=llm_limit,
                                  audit_sink=sink)  # fmt: skip
        log.info("audit %s", json.dumps(stats))
    except Exception as exc:
        log.error("audit failed: %s", type(exc).__name__)


def log_embedding(store: Store, router: Any, limit: int) -> None:
    """TS-E2-02: chunk and embed on the local Ollama. Counts only in the log; never stops the sync."""
    from app.config import get_settings
    from app.ingest.chunks import embed_cvs
    from app.llm.router import AllRoutesFailed

    try:
        stats = embed_cvs(store, router, get_settings().embedding_model, limit)
        log.info("cv-embed %s", json.dumps(stats))
    except AllRoutesFailed:
        log.warning("cv-embed skipped: Ollama not reachable (is `ollama serve` running?)")
    except Exception as exc:
        log.error("cv-embed failed: %s", type(exc).__name__)


def beat(path: str) -> None:
    """Record a successful sync for the health check (a failure to write is logged, not fatal)."""
    try:
        with open(path, "w") as handle:
            handle.write(str(int(time.time())))
    except OSError as exc:
        log.warning("cannot write heartbeat: %s", type(exc).__name__)


def healthy(path: str = HEARTBEAT, max_age_s: int = 900) -> bool:
    """True if the last successful sync was less than max_age_s ago (3 missed 5-minute runs)."""
    try:
        return time.time() - os.path.getmtime(path) < max_age_s
    except OSError:
        return False


def _settings() -> dict[str, Any]:
    dsn = os.getenv("AGENTS_ATS_DATABASE_URL", "")
    mongo = os.getenv("AGENTS_MONGODB_URI", "")
    if not dsn or not mongo:
        raise SystemExit("Set AGENTS_ATS_DATABASE_URL (talentscout_reader role) and AGENTS_MONGODB_URI.")
    return {
        "dsn": dsn,
        "mongo": mongo,
        "db": os.getenv("AGENTS_MONGODB_DB", "talentscout"),
        "uploads": os.getenv("AGENTS_ATS_UPLOADS_DIR") or None,
        "interval": max(60, int(os.getenv("AGENTS_CONNECTOR_INTERVAL_SECONDS", "300"))),
        # CVs parsed per cycle (TS-E2-07); 0 turns parsing off.
        "parse_limit": max(0, int(os.getenv("AGENTS_CONNECTOR_PARSE_LIMIT", "200"))),
        # Candidates chunked and embedded per cycle on the local Ollama (TS-E2-02); 0 turns it off.
        "embed_limit": max(0, int(os.getenv("AGENTS_CONNECTOR_EMBED_LIMIT", "100"))),
        # Submissions audited per cycle (TS-E7-04); rules only, so cheap. 0 turns the audit off.
        "audit_limit": max(0, int(os.getenv("AGENTS_CONNECTOR_AUDIT_LIMIT", "2000"))),
        # Detail-accuracy checks on the local model per cycle (TS-E7-01); 0 = rules only.
        "audit_llm_limit": max(0, int(os.getenv("AGENTS_CONNECTOR_AUDIT_LLM_LIMIT", "20"))),
    }


def main(argv: list[str] | None = None) -> int:
    from app.connector.source import AtsSource
    from app.connector.store import MongoStore

    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--allow-mass-delete", action="store_true", help="with --once: accept a large delete")
    parser.add_argument("--healthcheck", action="store_true", help="exit 0 if the last good sync is recent")
    args = parser.parse_args(argv)
    if args.healthcheck:
        return 0 if healthy() else 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = _settings()
    store = MongoStore(cfg["mongo"], cfg["db"])
    router = sink = None
    if cfg["embed_limit"] or cfg["audit_llm_limit"]:
        from app.llm.router import router_from_settings

        router = router_from_settings()
    if cfg["audit_llm_limit"]:
        from app.audit.events import MongoAuditSink

        # Every model call of the audit is recorded (TS-E1-06); without the sink, rules only.
        sink = MongoAuditSink(cfg["mongo"], os.getenv("AGENTS_AUDIT_DB", "talentscout_audit"))
    while True:
        try:
            with AtsSource(cfg["dsn"]) as source:
                stats = sync_once(source, store, cfg["uploads"], args.once and args.allow_mass_delete)
        except Exception as exc:  # e.g. the ATS database is down; logged without the DSN
            stats = {"ok": False, "error": f"cannot connect to the ATS database: {type(exc).__name__}"}
            store.save_run(stats)
        # Counts only: no names, emails or other row content in the log (BR-4).
        (log.info if stats["ok"] else log.error)("sync %s", json.dumps(stats))
        if stats["ok"]:
            try:  # TS-E5-10: retention (default 12 months after the last ATS activity); counts only
                from app.privacy.dpdp import purge_expired

                purged = purge_expired(store, audit_sink=sink)
                if purged:
                    log.info("retention purged %d candidate(s)", purged)
            except Exception as exc:
                log.error("retention purge failed: %s", type(exc).__name__)
            if cfg["parse_limit"]:
                try:  # counts only in the log, never CV content
                    log.info("cv-parse %s", json.dumps(parse_cvs(store, cfg["uploads"], cfg["parse_limit"])))
                except Exception as exc:  # a parse problem never stops the sync
                    log.error("cv-parse failed: %s", type(exc).__name__)
            if cfg["audit_limit"]:
                log_audit(store, cfg["audit_limit"], router if cfg["audit_llm_limit"] else None,
                          cfg["audit_llm_limit"], sink)  # fmt: skip
            if router is not None and cfg["embed_limit"]:
                log_embedding(store, router, cfg["embed_limit"])
            beat(HEARTBEAT)
        if args.once:
            return 0 if stats["ok"] else 1
        time.sleep(cfg["interval"])


if __name__ == "__main__":
    sys.exit(main())

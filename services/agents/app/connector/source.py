"""Read side of the ATS connector: PostgreSQL through the SELECT-only `talentscout_reader` role.

Change detection uses a fingerprint per row (md5 of the synced columns), computed in PostgreSQL.
The ATS does not bump `updated_at` on every write (for example, unlinking candidates when a
requirement is deleted), so a watermark on `updated_at` alone would miss changes and deletes.
Only ids and hashes cross the network on each run; full rows only for new or changed ids.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.connector.mapping import CANDIDATE_COLUMNS, REQUIREMENT_COLUMNS, TEAM_MEMBER_COLUMNS

TABLES = {
    "candidates": CANDIDATE_COLUMNS,
    "requirements": REQUIREMENT_COLUMNS,
    "team_members": TEAM_MEMBER_COLUMNS,
}
BATCH = 500


class AtsSource:
    def __init__(self, dsn: str, connect_timeout: int = 10) -> None:
        # Read-only at the session level too, on top of the role's own default (defence in depth).
        self._conn = psycopg.connect(
            dsn,
            connect_timeout=connect_timeout,
            options="-c default_transaction_read_only=on -c statement_timeout=30000",
            row_factory=dict_row,
            autocommit=True,
        )
        self._columns: dict[str, list[str]] = {}

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> AtsSource:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def columns(self, table: str) -> list[str]:
        """The wanted columns that exist in this ATS database (older schemas lack some)."""
        if table not in self._columns:
            rows = self._conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s",
                (table,),
            ).fetchall()
            present = {r["column_name"] for r in rows}
            if "id" not in present:
                raise RuntimeError(f"ATS table {table!r} is missing or not readable by this role")
            self._columns[table] = [c for c in TABLES[table] if c in present]
        return self._columns[table]

    def missing_columns(self, table: str) -> list[str]:
        return [c for c in TABLES[table] if c not in self.columns(table)]

    def _row_expr(self, table: str) -> sql.Composable:
        cols = sql.SQL(", ").join(sql.Identifier(c) for c in self.columns(table))
        return sql.SQL("md5(ROW({cols})::text)").format(cols=cols)

    def fingerprints(self, table: str) -> dict[int, str]:
        query = sql.SQL("SELECT id, {h} AS h FROM {t}").format(
            h=self._row_expr(table), t=sql.Identifier(table)
        )
        # Table and column names come from the constant allow-list in mapping.py and are quoted by
        # psycopg.sql.Identifier; no user input reaches the query text. (Semgrep's rule targets raw
        # string-built SQL; this is psycopg's safe composition.)
        rows = self._conn.execute(query).fetchall()  # nosemgrep
        return {int(r["id"]): r["h"] for r in rows}

    def fetch(self, table: str, ids: Sequence[int]) -> Iterator[dict[str, Any]]:
        cols = sql.SQL(", ").join(sql.Identifier(c) for c in self.columns(table))
        query = sql.SQL("SELECT {cols}, {h} AS _hash FROM {t} WHERE id = ANY(%s)").format(
            cols=cols, h=self._row_expr(table), t=sql.Identifier(table)
        )
        ids = list(ids)
        for start in range(0, len(ids), BATCH):
            batch = ids[start : start + BATCH]  # ids are bound as a parameter, never formatted in
            yield from self._conn.execute(query, (batch,)).fetchall()  # nosemgrep

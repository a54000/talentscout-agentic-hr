"""Atlas Search indexes on `resume_chunks`, defined as code (TS-E2-03, FR-CAND-2).

  python -m app.search.indexes            # create or update; prints what it did
  python -m app.search.indexes --wait     # also wait until both indexes can be queried

Compose runs this inside the one-shot `mongo-setup` service, so every environment (the Mac, a
fresh laptop, CI) gets the same two indexes. Running it again changes nothing; a changed
definition below is applied with updateSearchIndex instead of a drop, so search keeps working.

  vector_index  $vectorSearch on `embedding`: 768 dims (nomic-embed-text), cosine,
                pre-filters on candidateRef, section and embeddingModel
  text_index    $search (Lucene) on the masked chunk text, for exact skill words such as "EKS"

Two of the three search indexes a free Atlas cluster allows (ADR-0003).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any

from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.errors import CollectionInvalid, OperationFailure
from pymongo.operations import SearchIndexModel

COLLECTION = "resume_chunks"
EMBEDDING_DIMS = 768  # nomic-embed-text (TS-E2-02)

INDEXES: dict[str, dict[str, Any]] = {
    "vector_index": {
        "type": "vectorSearch",
        "definition": {
            "fields": [
                {"type": "vector", "path": "embedding", "numDimensions": EMBEDDING_DIMS,
                 "similarity": "cosine"},
                {"type": "filter", "path": "candidateRef"},
                {"type": "filter", "path": "section"},
                {"type": "filter", "path": "embeddingModel"},
            ]
        },
    },
    "text_index": {
        "type": "search",
        "definition": {
            "mappings": {
                "dynamic": False,
                "fields": {
                    "text": {"type": "string", "analyzer": "lucene.english"},
                    "candidateRef": {"type": "token"},
                    "section": {"type": "token"},
                },
            }
        },
    },
}  # fmt: skip


def _existing(coll: Collection) -> dict[str, dict[str, Any]]:
    return {ix["name"]: ix for ix in coll.list_search_indexes()}


def _covers(stored: Any, wanted: Any) -> bool:
    """True if everything we set is in the stored definition (Atlas adds defaults such as norms)."""
    if isinstance(wanted, dict):
        return isinstance(stored, dict) and all(
            k in stored and _covers(stored[k], v) for k, v in wanted.items()
        )
    if isinstance(wanted, list):
        return isinstance(stored, list) and len(stored) == len(wanted) and all(map(_covers, stored, wanted))
    return stored == wanted


def _same(current: dict[str, Any], wanted: dict[str, Any]) -> bool:
    return _covers(current.get("latestDefinition") or current.get("definition") or {}, wanted)


SEARCH_STARTING = 125  # CommandFailed: "Error connecting to Search Index Management service"


def _existing_when_ready(
    coll: Collection, timeout_s: int, sleep: Any = time.sleep
) -> dict[str, dict[str, Any]]:
    """The search service (mongot) can start after mongod answers: wait for it instead of failing."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return _existing(coll)
        except OperationFailure as exc:
            if exc.code != SEARCH_STARTING or time.monotonic() > deadline:
                raise
            time.sleep(2)


def ensure(db: Any, wait: bool = False, timeout_s: int = 180) -> dict[str, str]:
    """Create missing indexes, update changed ones, leave the rest. Returns name -> action."""
    try:
        db.create_collection(COLLECTION)  # search indexes need the collection to exist
    except CollectionInvalid:
        pass
    coll = db[COLLECTION]
    have, done = _existing_when_ready(coll, timeout_s), {}
    for name, spec in INDEXES.items():
        if name not in have:
            model = SearchIndexModel(definition=spec["definition"], name=name, type=spec["type"])
            coll.create_search_index(model)
            done[name] = "created"
        elif not _same(have[name], spec["definition"]):
            coll.update_search_index(name, spec["definition"])
            done[name] = "updated"
        else:
            done[name] = "unchanged"
    if wait:
        wait_ready(coll, timeout_s)
    return done


def wait_ready(coll: Collection, timeout_s: int = 180) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        have = _existing(coll)
        if all(have.get(n, {}).get("queryable") for n in INDEXES):
            return
        if time.monotonic() > deadline:
            states = {n: have.get(n, {}).get("status", "missing") for n in INDEXES}
            raise TimeoutError(f"search indexes not ready after {timeout_s}s: {states}")
        time.sleep(2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", action="store_true", help="wait until both indexes are queryable")
    args = parser.parse_args(argv)
    uri = os.getenv("AGENTS_MONGO_ROOT_URI") or os.getenv("AGENTS_MONGODB_URI", "")
    if not uri:
        print("Set AGENTS_MONGO_ROOT_URI or AGENTS_MONGODB_URI", file=sys.stderr)
        return 2
    client = MongoClient(uri, serverSelectionTimeoutMS=30000)
    try:
        done = ensure(client[os.getenv("AGENTS_MONGODB_DB", "talentscout")], wait=args.wait)
    except OperationFailure as exc:
        # A plain MongoDB (no mongot) cannot hold search indexes: say so instead of a stack trace.
        print(f"search indexes: not supported by this MongoDB ({exc.code}): use mongodb-atlas-local",
              file=sys.stderr)  # fmt: skip
        return 3
    print("search indexes:", ", ".join(f"{n} {a}" for n, a in done.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

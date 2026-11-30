"""TS-E2-03: vector_index and text_index on resume_chunks exist after setup, and setup is idempotent."""

import copy
import math
import os
import time
import uuid

import pytest

from app.search import indexes as ix


class FakeCollection:
    """Behaves like Atlas: stores definitions with extra defaults added, as atlas-local does."""

    def __init__(self):
        self.stored, self.calls = {}, []

    def list_search_indexes(self):
        return [{"name": n, "latestDefinition": d, "queryable": True} for n, d in self.stored.items()]

    def create_search_index(self, model):
        doc = model.document
        stored = copy.deepcopy(doc["definition"])
        if doc["type"] == "search":  # Atlas adds defaults to string fields
            stored["mappings"]["fields"]["text"].update(norms="include", store=True)
        self.stored[doc["name"]] = stored
        self.calls.append(("create", doc["name"]))

    def update_search_index(self, name, definition):
        self.stored[name] = copy.deepcopy(definition)
        self.calls.append(("update", name))


class FakeDb:
    def __init__(self):
        self.coll = FakeCollection()

    def create_collection(self, name):
        pass

    def __getitem__(self, name):
        assert name == "resume_chunks"
        return self.coll


def test_setup_creates_both_indexes_then_changes_nothing():
    db = FakeDb()
    assert ix.ensure(db) == {"vector_index": "created", "text_index": "created"}
    assert ix.ensure(db) == {"vector_index": "unchanged", "text_index": "unchanged"}
    assert [c[0] for c in db.coll.calls] == ["create", "create"]


def test_setup_waits_while_the_search_service_is_still_starting(monkeypatch):
    from pymongo.errors import OperationFailure

    db = FakeDb()
    real, calls = db.coll.list_search_indexes, []

    def starting():
        calls.append(1)
        if len(calls) < 3:
            raise OperationFailure("Error connecting to Search Index Management service.", code=125)
        return real()

    db.coll.list_search_indexes = starting
    monkeypatch.setattr(ix.time, "sleep", lambda s: None)
    assert ix.ensure(db) == {"vector_index": "created", "text_index": "created"} and len(calls) >= 3


def test_other_errors_are_not_retried(monkeypatch):
    from pymongo.errors import OperationFailure

    db = FakeDb()

    def denied():
        raise OperationFailure("not authorized", code=13)

    db.coll.list_search_indexes = denied
    with pytest.raises(OperationFailure):
        ix.ensure(db)


def test_a_changed_definition_is_updated_in_place(monkeypatch):
    db = FakeDb()
    ix.ensure(db)
    wanted = copy.deepcopy(ix.INDEXES)
    wanted["vector_index"]["definition"]["fields"][0]["similarity"] = "dotProduct"
    monkeypatch.setattr(ix, "INDEXES", wanted)
    assert ix.ensure(db)["vector_index"] == "updated"
    assert ("update", "vector_index") in db.coll.calls


def test_the_vector_index_matches_the_embedding_model():
    vec = ix.INDEXES["vector_index"]["definition"]["fields"]
    assert vec[0] == {"type": "vector", "path": "embedding", "numDimensions": 768, "similarity": "cosine"}
    assert {f["path"] for f in vec if f["type"] == "filter"} >= {"candidateRef"}


ATLAS = os.getenv("AGENTS_TEST_ATLAS_URI")


@pytest.mark.skipif(not ATLAS, reason="needs mongodb-atlas-local (AGENTS_TEST_ATLAS_URI)")
def test_on_atlas_local_both_indexes_answer_queries_and_a_rerun_is_idempotent():
    from pymongo import MongoClient

    client = MongoClient(ATLAS, serverSelectionTimeoutMS=30000)
    name = f"ts_index_test_{uuid.uuid4().hex[:8]}"
    db = client[name]
    try:
        assert ix.ensure(db, wait=True) == {"vector_index": "created", "text_index": "created"}
        assert ix.ensure(db, wait=True) == {"vector_index": "unchanged", "text_index": "unchanged"}

        def unit(i):  # synthetic 768-dim vectors pointing in different directions
            v = [0.0] * 768
            v[i] = 1.0
            return v

        db.resume_chunks.insert_many([
            {"candidateRef": "ats:1", "section": "experience", "embeddingModel": "nomic-embed-text",
             "text": "Ran EKS clusters with Terraform for 40 services", "embedding": unit(0)},
            {"candidateRef": "ats:2", "section": "skills", "embeddingModel": "nomic-embed-text",
             "text": "Payroll, statutory compliance, Excel", "embedding": unit(1)},
        ])  # fmt: skip
        near = [math.sqrt(0.5)] * 2 + [0.0] * 766  # equally close to both chunks

        def vector(filter_=None):
            stage = {"index": "vector_index", "path": "embedding", "queryVector": near,
                     "numCandidates": 10, "limit": 5}  # fmt: skip
            if filter_:
                stage["filter"] = filter_
            return [d["candidateRef"] for d in db.resume_chunks.aggregate([{"$vectorSearch": stage}])]

        def text(word):
            q = [{"$search": {"index": "text_index", "text": {"query": word, "path": "text"}}}]
            return [d["candidateRef"] for d in db.resume_chunks.aggregate(q)]

        # Indexing is asynchronous: wait for both documents to be searchable.
        for _ in range(60):
            if len(vector()) == 2 and text("terraform"):
                break
            time.sleep(1)
        assert sorted(vector()) == ["ats:1", "ats:2"]
        assert vector({"candidateRef": {"$eq": "ats:2"}}) == ["ats:2"]  # pre-filter by candidate
        assert text("terraform") == ["ats:1"] and text("payroll") == ["ats:2"]
    finally:
        client.drop_database(name)
        client.close()

"""Retrieval evaluation, hybrid vs keyword vs vector (TS-E2-06). Synthetic data only.

On the Mac, once (Ollama with nomic-embed-text and the compose stack running; a few minutes):
     cd services/agents
     .venv/bin/python scripts/eval_retrieval.py --record --local --write-baseline
  --record   embeds the synthetic set and saves tests/data/retrieval_eval_vectors.json;
  --local    measures on the compose MongoDB (127.0.0.1:27017, root password from the repo's .env,
             never printed), in a throw-away database named ts_eval_* that is dropped afterwards;
  --write-baseline saves tests/data/retrieval_eval_baseline.json.
Commit both files (synthetic text only). CI then replays the vectors on its atlas-local and gates
on the baseline (tests/test_retrieval_eval.py). Elsewhere: --uri <atlas-local URI> instead of --local.

Without recorded vectors only keyword search is measured.
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.search import golden  # noqa: E402


def record() -> None:
    from app.config import get_settings
    from app.ingest.chunks import EMBED_TASK
    from app.llm.router import router_from_settings

    model, router = get_settings().embedding_model, router_from_settings()
    texts = golden.texts_to_embed(golden.load())
    vectors: dict[str, list[float]] = {}
    for i in range(0, len(texts), 32):
        batch = texts[i : i + 32]
        for text, vec in zip(batch, router.embed(EMBED_TASK, batch, model).vectors, strict=True):
            vectors[golden.key(text)] = [round(x, 5) for x in vec]
    golden.VECTORS_PATH.write_text(json.dumps({"model": model, "vectors": vectors}) + "\n")
    print(f"recorded {len(vectors)} vectors ({model}) -> {golden.VECTORS_PATH}")


def local_uri() -> str:
    """The compose MongoDB on this Mac, as root (only root may create the ts_eval_* database and
    its search indexes). The password is read from the repo's .env and never printed."""
    import re
    from urllib.parse import quote

    env = (Path(__file__).resolve().parents[3] / ".env").read_text()
    found = re.search(r"^MONGO_ROOT_PASSWORD=(.+)$", env, re.M)
    if not found:
        raise SystemExit("MONGO_ROOT_PASSWORD is not set in .env")
    secret = quote(found.group(1).strip(), safe="")
    return f"mongodb://talentscout_root:{secret}@127.0.0.1:27017/?directConnection=true&authSource=admin"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true", help="embed the set with the local model and save it")
    ap.add_argument("--uri", help="atlas-local MongoDB to measure on")
    ap.add_argument(
        "--local", action="store_true", help="the Mac's compose MongoDB (root password from .env)"
    )
    ap.add_argument("--check", action="store_true", help="exit 1 if the gate fails")
    ap.add_argument("--write-baseline", action="store_true")
    a = ap.parse_args()
    if a.record:
        record()
    if a.local:
        a.uri = local_uri()
    if not a.uri:
        return 0
    from pymongo import MongoClient

    from app.search.hybrid import MongoSearchStore

    vectors = golden.load_vectors()
    modes = golden.MODES if vectors else ("keyword",)
    client = MongoClient(a.uri, serverSelectionTimeoutMS=30000)
    name = f"ts_eval_{uuid.uuid4().hex[:8]}"
    try:
        golden.seed_atlas(client[name], vectors)
        result = golden.run(MongoSearchStore(client[name], "nomic-embed-text"),
                            golden.recorded_embedder(vectors or {}), modes)  # fmt: skip
    finally:
        client.drop_database(name)
        client.close()
    print(golden.table(result))
    if not vectors:
        print("(no recorded vectors: keyword only; record them on the Mac with --record)")
    summary = {"vectors": bool(vectors), "modes": result["modes"]}
    if a.write_baseline:
        golden.BASELINE_PATH.write_text(json.dumps(summary, indent=1) + "\n")
        print(f"baseline -> {golden.BASELINE_PATH}")
    if a.check:
        baseline = json.loads(golden.BASELINE_PATH.read_text()) if golden.BASELINE_PATH.exists() else {}
        fails = golden.compare(result, baseline)
        for f in fails:
            print(f"GATE: {f}")
        return 1 if fails else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

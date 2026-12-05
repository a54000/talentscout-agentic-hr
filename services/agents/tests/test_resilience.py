"""TS-E6-07 (NFR-4): when the model is down during screening, the run pauses with its checkpoint
instead of dropping the candidates; a retry once the model is back screens them and goes on.
Synthetic UC-001 data."""

import pytest

from app.agents.supervisor.runs import MemoryRunRepo, create_run, execute_run, retry_run, sqlite_checkpointer
from app.agents.supervisor.screening import screening_worker
from app.agents.supervisor.workers import default_workers
from app.llm.router import AllRoutesFailed, ModelUnavailable
from tests.test_screening_parallel import SlowModel, SlowTools, found  # noqa: F401 - found is a fixture
from tests.test_sourcing_agent import REQ, uc001  # noqa: F401 - used by found


class DownModel:
    def __init__(self):
        self.calls = 0

    def complete(self, request):
        self.calls += 1
        raise AllRoutesFailed("no route answered task 'audit.evidence': local: ConnectError")


def test_screening_with_the_model_down_raises_instead_of_dropping_candidates(found):  # noqa: F811
    b, out = found
    state = {"run_id": "r", "requirement_ref": "ats:9001", "candidates": out["candidates"]}
    with pytest.raises(ModelUnavailable, match=r"no model answered for \d+ of 20"):
        screening_worker(SlowTools(b), DownModel(), concurrency=4)(state)


def test_a_run_pauses_while_the_model_is_down_and_a_retry_finishes_it(found, tmp_path):  # noqa: F811
    """UC-001's shortlisted CVs name every mandatory skill, so the model is not asked about them;
    the screening step here stands for one that needs the model while it is down."""
    b, _ = found
    repo, saver = MemoryRunRepo(), sqlite_checkpointer(str(tmp_path / "runs.sqlite"))
    tools, model, down = SlowTools(b), SlowModel(), {"on": True, "tries": 0}

    def workers():
        w = default_workers(tools, model)
        real = w["screening"]

        def screening(state):
            down["tries"] += 1
            if down["on"]:
                raise ModelUnavailable("screening: no model answered for 2 of 2 candidates")
            return real(state)

        return {**w, "screening": screening}

    run = create_run(REQ, repo, "rec-1")
    paused = execute_run(run, repo, workers=workers(), checkpointer=saver)
    assert paused["status"] == "paused" and "the model is not reachable" in paused["pauseReason"]
    searches = tools.calls.count("candidates.search_hybrid")
    assert searches == 1 and down["tries"] == 1

    down["on"] = False  # the model is back
    done = retry_run(run["_id"], repo, saver, workers=workers())
    assert done["status"] == "awaiting_approval" and "pauseReason" not in done
    events = repo.events(run["_id"])
    first_screening = next(
        e for e in events if e["type"] == "observation" and e["data"]["agent"] == "screening"
    )
    assert first_screening["data"]["qualified"] == 2  # the paused step ran again and screened them
    sourcing = [e for e in events if e["type"] == "observation" and e["data"]["agent"] == "sourcing"]
    assert tools.calls.count("candidates.search_hybrid") == len(sourcing)  # no search was lost or doubled
    assert [e["data"].get("status") for e in events if e["type"] == "status"][0] == "paused"
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))

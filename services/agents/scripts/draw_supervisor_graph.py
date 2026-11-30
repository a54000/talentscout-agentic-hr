"""Draw the supervisor graph from the code into docs (TS-E3-01).

python scripts/draw_supervisor_graph.py           # write docs/03-architecture/supervisor-graph.md
python scripts/draw_supervisor_graph.py --check   # exit 1 if the doc no longer matches the code (CI)
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.supervisor.graph import build_graph  # noqa: E402

DOC = Path(__file__).resolve().parents[3] / "docs" / "03-architecture" / "supervisor-graph.md"


def render() -> str:
    mermaid = build_graph().get_graph().draw_mermaid().strip()
    return (
        "# Supervisor graph (generated)\n\n"
        "Generated from `services/agents/app/agents/supervisor/graph.py` by "
        "`scripts/draw_supervisor_graph.py`; CI fails if it drifts from the code. Dotted arrows are "
        "the conditional edges chosen by `route_next` (LLD section 4).\n\n"
        f"```mermaid\n{mermaid}\n```\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render()
    if args.check:
        same = DOC.exists() and DOC.read_text() == text
        print("supervisor graph doc is up to date" if same else f"{DOC} is out of date: run without --check")
        return 0 if same else 1
    DOC.write_text(text)
    print(f"wrote {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Fallback smoke test on the Mac (TS-E6-01). Synthetic prompt only, pii=False.

  cd services/agents
  set -a && . ../../.env && set +a
  .venv/bin/python scripts/llm_fallback_smoke.py                 # real providers, in plan order
  .venv/bin/python scripts/llm_fallback_smoke.py --fail groq     # groq answers 429: expect gemini
  .venv/bin/python scripts/llm_fallback_smoke.py --fail groq gemini   # expect local (Ollama)

Prints the route that answered and the routes skipped, with why. No prompt or reply text, no keys.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.llm.router import LLMRequest, Router, default_routes  # noqa: E402

HOSTS = {"groq": "api.groq.com", "gemini": "generativelanguage.googleapis.com"}
PROMPT = (
    'Return JSON {"skills": [...]} for this synthetic JD: "AWS Cloud Architect. Must have: AWS, Terraform."'
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fail", nargs="*", default=[], choices=sorted(HOSTS), help="answer 429 for these")
    a = ap.parse_args()
    failing = {HOSTS[n] for n in a.fail}
    real = httpx.HTTPTransport()

    def transport(request: httpx.Request) -> httpx.Response:
        if request.url.host in failing:
            return httpx.Response(429, headers={"Retry-After": "30"}, json={"error": "simulated"})
        return real.handle_request(request)

    s = get_settings()
    router = Router(
        default_routes(s.ollama_url, s.local_model),
        client=httpx.Client(transport=httpx.MockTransport(transport)),
    )
    req = LLMRequest(task="requirement.analyse", pii=False, json_output=True, max_tokens=200,
                     messages=[{"role": "user", "content": PROMPT}])  # fmt: skip
    for n in (1, 2):
        out = router.complete(req)
        print(f"call {n}: answered by {out.route} ({out.model}) in {out.latency_s}s; "
              f"skipped: {out.attempts or 'none'}; reply {len(out.text)} chars")  # fmt: skip
    print(f"cooling: {router.cooling() or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

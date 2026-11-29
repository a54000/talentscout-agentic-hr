"""Copy the ATS JD/CV parser modules into the agent service (ADR-0009).

  python scripts/vendor_ats_parsers.py           # refresh services/agents/app/vendor/ats_parsers
  python scripts/vendor_ats_parsers.py --check   # CI: fail if the copy differs from apps/ats

The only change is turning the modules' imports of each other into package-relative imports.
Fix parser bugs in apps/ats (so the live ATS gets them too), then run this script.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "apps" / "ats"
DST = ROOT / "services" / "agents" / "app" / "vendor" / "ats_parsers"
MODULES = ["ats_pipeline", "skill_aliases", "taxonomy_core", "role_taxonomy", "domain_taxonomy", "role_profiles"]
HEADER = "# Vendored from apps/ats/{name}.py by scripts/vendor_ats_parsers.py. Do not edit here (ADR-0009).\n"


def transform(name: str, text: str) -> str:
    pattern = re.compile(r"^from (" + "|".join(MODULES) + r") import ", re.M)
    return HEADER.format(name=name) + pattern.sub(r"from .\1 import ", text)


def expected() -> dict[str, str]:
    files = {f"{m}.py": transform(m, (SRC / f"{m}.py").read_text(encoding="utf-8-sig")) for m in MODULES}
    digest = hashlib.sha256("".join(files[k] for k in sorted(files)).encode()).hexdigest()[:12]
    files["__init__.py"] = (
        '"""ATS parser modules, vendored (ADR-0009). Use app.tools.parsers, not these directly."""\n'
        f'PARSER_VERSION = "ats-{digest}"\n'
    )
    return files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    files = expected()
    if args.check:
        stale = [n for n, text in files.items() if not (DST / n).exists() or (DST / n).read_text() != text]
        if stale:
            print(f"Vendored ATS parsers are out of date: {stale}. Run: python scripts/vendor_ats_parsers.py")
            return 1
        print(f"Vendored ATS parsers match apps/ats ({files['__init__.py'].split('\"')[-2]})")
        return 0
    DST.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (DST / name).write_text(text)
    print(f"Wrote {len(files)} files to {DST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

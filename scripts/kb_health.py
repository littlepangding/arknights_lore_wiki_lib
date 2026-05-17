"""CLI shim around `libs.kb.health.collect`.

Default: walks the canonical KB roots (`data/kb`, `kb_summaries`,
`kb_relations`) and prints a JSON report covering raw counts, bake
counts, family distribution, and per-event/char staleness (raw hash
vs the hash recorded in the bake manifest).

Usage:
    .venv/bin/python -m scripts.kb_health
    .venv/bin/python -m scripts.kb_health --no-staleness   # skip hash recompute
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from libs.kb import health, paths
from libs.kb._io import serialize_for_json


def main() -> int:
    ap = argparse.ArgumentParser(description="KB counts + staleness report.")
    ap.add_argument("--kb-root", default=None,
                    help="Override the kb root (default: cwd/data/kb).")
    ap.add_argument("--summaries-root", default=None,
                    help="Override the summaries root (default: cwd/kb_summaries).")
    ap.add_argument("--relations-root", default=None,
                    help="Override the relations root (default: cwd/kb_relations).")
    ap.add_argument("--no-staleness", action="store_true",
                    help="Skip the per-event/char hash recompute "
                         "(faster; only reports missing-bake entries).")
    args = ap.parse_args()

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    summaries_root = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    relations_root = (
        Path(args.relations_root) if args.relations_root else paths.default_relations_root()
    )

    if not kb_root.is_dir():
        print(
            f"kb_health: kb root {kb_root} not found — "
            "run `python -m scripts.kb_build` first",
            file=sys.stderr,
        )
        return 1

    report = health.collect(
        kb_root,
        summaries_root if summaries_root.is_dir() else None,
        relations_root if relations_root.is_dir() else None,
        check_staleness=not args.no_staleness,
    )
    json.dump(serialize_for_json(report), sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

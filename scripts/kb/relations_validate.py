"""Validate that every relation `quote` in `kb/relations/chars/*.jsonl`
appears verbatim in the source char's handbook (profile + archive +
voice).

Report-only by default — the JSONL files are not mutated. Use the
report to decide whether to strip the failing rows, re-bake under a
stronger model, or accept them as known drift.

Whitespace is stripped from both sides before substring matching;
every other character (punctuation, quote marks, ellipsis variants)
must match exactly. That's deliberate — a real quote round-tripped
through the LLM should preserve its punctuation; if it doesn't, it's
paraphrased, not quoted, and that's the failure mode the contract
forbids.

Usage:

    .venv/bin/python -m scripts.kb.relations_validate
    .venv/bin/python -m scripts.kb.relations_validate --json > /tmp/report.json
    .venv/bin/python -m scripts.kb.relations_validate --by-char
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter

from libs.kb import paths
from libs.kb.relations_validate import validate_all


def _truncate(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit JSON report (machine-readable; for piping into tools)",
    )
    parser.add_argument(
        "--by-char",
        action="store_true",
        help="group human-readable output by char_id (default: flat list)",
    )
    parser.add_argument(
        "--quote-width",
        type=int,
        default=70,
        help="truncate displayed quotes to N chars (default 70)",
    )
    args = parser.parse_args(argv)

    kb_root = paths.default_kb_root()
    relations_root = paths.default_relations_root()
    report = validate_all(kb_root, relations_root)

    if args.json:
        json.dump(
            {
                "chars_checked": report.chars_checked,
                "rows_checked": report.rows_checked,
                "rows_grounded": report.rows_grounded,
                "misses": [m.__dict__ for m in report.misses],
            },
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        sys.stdout.write("\n")
        return 0

    print(
        f"chars checked: {report.chars_checked}   "
        f"rows checked: {report.rows_checked}   "
        f"rows with quote: {report.rows_grounded}"
    )
    n = len(report.misses)
    if n == 0:
        print("all quotes verified verbatim against handbooks ✓")
        return 0

    empty_handbook = sum(1 for m in report.misses if m.handbook_empty)
    print(
        f"quote misses: {n} "
        f"({100 * report.miss_rate:.1f}% of grounded rows; "
        f"{empty_handbook} from chars with empty handbooks)"
    )

    by_section = Counter(m.source_section for m in report.misses)
    print("by source_section:")
    for label, k in by_section.most_common():
        print(f"  {k:4d}  {label}")

    if args.by_char:
        chars = Counter(m.char_id for m in report.misses).most_common()
        print(f"\nby char ({len(chars)} chars affected):")
        for cid, k in chars:
            empty = " (empty handbook)" if any(
                m.handbook_empty for m in report.misses if m.char_id == cid
            ) else ""
            print(f"  {cid}: {k} miss(es){empty}")
            for m in report.misses:
                if m.char_id != cid:
                    continue
                print(
                    f"    [{m.source_section!s}] {m.type} → {m.tail_name!r}\n"
                    f"        quote: {_truncate(m.quote, args.quote_width)!r}"
                )
    else:
        print("\nmisses:")
        for m in report.misses:
            tag = " (empty handbook)" if m.handbook_empty else ""
            print(
                f"  {m.char_id} [{m.source_section!s}]{tag} "
                f"{m.type} → {m.tail_name!r}\n"
                f"      quote: {_truncate(m.quote, args.quote_width)!r}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())

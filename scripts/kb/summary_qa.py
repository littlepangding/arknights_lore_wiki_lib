"""CLI shim around :mod:`libs.kb.summary_qa`.

Walks the baked event summaries and reports four kinds of suspicious
patterns in the `<关键人物>` blocks (unresolved names, tier-D singletons,
role-phrase noise, summary-but-no-participant operator claims).

Usage::

    .venv/bin/python -m scripts.kb.summary_qa                    # md to stdout
    .venv/bin/python -m scripts.kb.summary_qa --json              # json to stdout
    .venv/bin/python -m scripts.kb.summary_qa --output tmp/qa.md  # md to file

No LLM. Read-only over the KB; never mutates entities.jsonl, summaries,
or relations. Output is meant to drive curation work in
`entities_curated.jsonl` (see PR3.4) and surface patterns that the
build-time `--min-event-count` filter hides.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from libs.kb import paths, query, summary_qa
from libs.kb._io import serialize_for_json


def _report_to_dict(report: summary_qa.QAReport) -> dict:
    return {
        "totals": {
            "unresolved": len(report.unresolved),
            "singletons": len(report.singletons),
            "role_phrases": len(report.role_phrases),
            "summary_without_participant": len(report.summary_without_participant),
            "total": report.total_findings(),
        },
        "unresolved": [asdict(r) for r in report.unresolved],
        "singletons": [asdict(r) for r in report.singletons],
        "role_phrases": [asdict(r) for r in report.role_phrases],
        "summary_without_participant": [
            asdict(r) for r in report.summary_without_participant
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Read-only QA report over baked event summaries.",
    )
    ap.add_argument("--kb-root", default=None,
                    help="Override the kb root (default: cwd/kb/data).")
    ap.add_argument("--summaries-root", default=None,
                    help="Override the summaries root (default: cwd/kb/summaries).")
    ap.add_argument("--output", default=None,
                    help="Write the markdown report to this path "
                         "(default: stdout). The parent dir is created.")
    ap.add_argument("--json", action="store_true",
                    help="Emit JSON instead of markdown.")
    args = ap.parse_args()

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    summaries_root = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    if not kb_root.is_dir():
        print(
            f"summary_qa: kb root {kb_root} not found — "
            "run `python -m scripts.kb.build` first",
            file=sys.stderr,
        )
        return 1

    kb = query.load_kb(
        kb_root, summaries_root=summaries_root if summaries_root.is_dir() else None,
    )
    report = summary_qa.build_qa_report(kb)

    if args.json:
        payload = serialize_for_json(_report_to_dict(report))
        if args.output:
            outp = Path(args.output)
            outp.parent.mkdir(parents=True, exist_ok=True)
            outp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
            print(f"summary_qa: wrote {outp}", file=sys.stderr)
        else:
            json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
        return 0

    md = summary_qa.render_report(report)
    if args.output:
        outp = Path(args.output)
        outp.parent.mkdir(parents=True, exist_ok=True)
        outp.write_text(md, encoding="utf-8")
        print(
            f"summary_qa: wrote {outp} — total findings: {report.total_findings()}",
            file=sys.stderr,
        )
    else:
        sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

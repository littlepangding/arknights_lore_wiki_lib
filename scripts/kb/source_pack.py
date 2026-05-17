"""Build a source pack for one claim and print it as JSON.

The pack is the auditor's deterministic evidence bundle — verbatim
stage chunks, handbook sections, card, relation hints — surfaced so an
agent (or `kb_audit_claim`) can ground a claim against a frozen
context. No LLM call here; this is the gate that runs *before* an LLM
verdict.

Examples:

    .venv/bin/python -m scripts.kb.source_pack \\
        --claim "她仅凭书刀便令整座玉门瞬间断电" \\
        --char-id char_010_chen \\
        --citation "（出自：干员档案/赤刃明霄陈）"

    .venv/bin/python -m scripts.kb.source_pack \\
        --claim "陈与林雨霞共骑一辆自行车" \\
        --char-id char_010_chen \\
        --citation "（出自：活动总结/多索雷斯假日）"

    .venv/bin/python -m scripts.kb.source_pack \\
        --claim "年口中会做饭的弟弟是黍" \\
        --char-id char_2014_nian
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from libs.kb import paths, query, source_pack


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claim", required=True, help="The wiki claim to ground.")
    parser.add_argument(
        "--char-id",
        default="",
        help="Anchor on this operator id (legacy; takes precedence).",
    )
    parser.add_argument(
        "--entity-id",
        default="",
        help="Anchor on any entity id (operator char_*, ent_*, or "
        "`extended_char_*` wiki stem).",
    )
    parser.add_argument(
        "--name",
        default="",
        help="Free-form name/alias; resolved through the entity registry. "
        "Exits 2 with candidates on ambiguity.",
    )
    parser.add_argument(
        "--citation",
        default="",
        help="The raw wiki cite string, e.g. '(出自：活动剧情/苦难摇篮)'.",
    )
    parser.add_argument(
        "--max-stages",
        type=int,
        default=source_pack.DEFAULT_MAX_STAGES,
        help=f"Cap on candidate stage chunks (default {source_pack.DEFAULT_MAX_STAGES}).",
    )
    parser.add_argument(
        "--max-stage-chars",
        type=int,
        default=source_pack.DEFAULT_MAX_STAGE_CHARS,
        help=f"Per-stage char cap (default {source_pack.DEFAULT_MAX_STAGE_CHARS}). "
        "Stages exceeding this are truncated; `truncated=True` on the row.",
    )
    parser.add_argument(
        "--kb-root",
        default="",
        help=f"KB input root. Defaults to ./{paths.KB_DIRNAME}.",
    )
    parser.add_argument(
        "--summaries-root",
        default="",
        help=f"Summaries root (used by KB load for grep --in summaries). "
        f"Defaults to ./{paths.SUMMARIES_DIRNAME}; ignored if absent.",
    )
    args = parser.parse_args()
    anchor_count = sum(1 for x in (args.char_id, args.entity_id, args.name) if x)
    if anchor_count > 1:
        parser.error("at most one of --char-id / --entity-id / --name may be given.")

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    if not kb_root.is_dir():
        sys.exit(
            f"kb_source_pack: kb root {kb_root} not found — "
            "run `python -m scripts.kb.build` first"
        )
    summaries_root: Path | None = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    if summaries_root is not None and not summaries_root.is_dir():
        summaries_root = None

    kb = query.load_kb(kb_root, summaries_root)

    char_id_arg: str | None = args.char_id or None
    entity_id_arg: str | None = args.entity_id or None
    if args.name and not (char_id_arg or entity_id_arg):
        r = query.resolve_name(kb, args.name)
        if r.kind == "ambiguous":
            sys.stderr.write(
                f"kb_source_pack: --name {args.name!r} is ambiguous; "
                f"pass --entity-id one of: {', '.join(r.candidates)}\n"
            )
            sys.exit(2)
        if r.kind == "missing":
            sys.exit(f"kb_source_pack: --name {args.name!r} not found in entity registry")
        entity_id_arg = r.entity_id

    pack = source_pack.build_source_pack(
        kb,
        claim=args.claim,
        char_id=char_id_arg,
        entity_id=entity_id_arg,
        citation=args.citation or None,
        max_stages=args.max_stages,
        max_stage_chars=args.max_stage_chars,
    )
    print(json.dumps(source_pack.to_json_dict(pack), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

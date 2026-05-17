"""Audit a single wiki claim — one LLM verdict on a frozen source pack.

The gate-style usage: build the pack first (`kb_source_pack`), review
it, *then* pay for the LLM verdict. Or pass `--claim` / `--char-id` /
`--citation` directly to do both in one shot (the pack is rebuilt
fresh — no caching).

Examples:

    # one-shot
    .venv/bin/python -m scripts.kb.audit_claim \\
        --claim "她仅凭书刀便令整座玉门瞬间断电" \\
        --char-id char_010_chen \\
        --citation "（出自：干员档案/赤刃明霄陈）"

    # frozen pack
    .venv/bin/python -m scripts.kb.source_pack ... > /tmp/pack.json
    # (inspect /tmp/pack.json)
    .venv/bin/python -m scripts.kb.audit_claim --pack-file /tmp/pack.json

    # cost estimate, no LLM
    .venv/bin/python -m scripts.kb.audit_claim --claim ... --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from libs.core.bases import set_llm_archive_dir, try_get_value
from libs.kb import audit_claim as audit_claim_lib
from libs.kb import paths, query, source_pack
from libs.kb._io import serialize_for_json
from libs.core.llm_clients import add_llm_args, build_client_from_args


def _build_pack_from_args(args: argparse.Namespace) -> source_pack.SourcePack:
    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    if not kb_root.is_dir():
        sys.exit(f"kb_audit_claim: kb root {kb_root} not found")
    summaries_root: Path | None = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    if summaries_root is not None and not summaries_root.is_dir():
        summaries_root = None
    kb = query.load_kb(kb_root, summaries_root)

    # Anchor selection: --char-id > --entity-id > --name (resolver).
    # Exactly one path actually runs; the argparse layer catches the
    # caller passing more than one anchor flag.
    char_id_arg: str | None = args.char_id or None
    entity_id_arg: str | None = args.entity_id or None
    if args.name and not (char_id_arg or entity_id_arg):
        r = query.resolve_name(kb, args.name)
        if r.kind == "ambiguous":
            sys.stderr.write(
                f"kb_audit_claim: --name {args.name!r} is ambiguous; "
                f"pass --entity-id one of: {', '.join(r.candidates)}\n"
            )
            sys.exit(2)
        if r.kind == "missing":
            sys.exit(f"kb_audit_claim: --name {args.name!r} not found in entity registry")
        entity_id_arg = r.entity_id

    return source_pack.build_source_pack(
        kb,
        claim=args.claim,
        char_id=char_id_arg,
        entity_id=entity_id_arg,
        citation=args.citation or None,
        max_stages=args.max_stages,
        max_stage_chars=args.max_stage_chars,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)

    src = parser.add_argument_group("source pack (one of --claim or --pack-file)")
    src.add_argument("--claim", default="", help="The claim to ground.")
    src.add_argument("--char-id", default="",
                     help="Anchor on this operator id (legacy; takes precedence).")
    src.add_argument("--entity-id", default="",
                     help="Anchor on any entity id (operator char_*, ent_*, "
                     "or `extended_char_*` wiki stem).")
    src.add_argument("--name", default="",
                     help="Free-form name/alias; resolved through the entity "
                     "registry. Exits 2 with candidates on ambiguity.")
    src.add_argument("--citation", default="", help="Raw wiki cite string.")
    src.add_argument("--pack-file", default="",
                     help="Path to a frozen source_pack JSON (alternative to "
                     "rebuilding from --claim).")

    parser.add_argument("--max-stages", type=int, default=source_pack.DEFAULT_MAX_STAGES)
    parser.add_argument("--max-stage-chars", type=int, default=source_pack.DEFAULT_MAX_STAGE_CHARS)

    add_llm_args(parser)

    parser.add_argument("--dry-run", action="store_true",
                        help="Build the prompt + print the would-be cost; no LLM call.")
    parser.add_argument("--show-prompt", action="store_true",
                        help="Print the user prompt before the verdict JSON.")

    parser.add_argument("--kb-root", default="")
    parser.add_argument("--summaries-root", default="")

    args = parser.parse_args()

    if args.pack_file and args.claim:
        parser.error("--pack-file and --claim are mutually exclusive.")
    if not args.pack_file and not args.claim:
        parser.error("either --pack-file or --claim is required.")
    anchor_count = sum(1 for x in (args.char_id, args.entity_id, args.name) if x)
    if anchor_count > 1:
        parser.error("at most one of --char-id / --entity-id / --name may be given.")

    if args.pack_file:
        raw = json.loads(Path(args.pack_file).read_text(encoding="utf-8"))
        pack = source_pack.from_json_dict(raw)
    else:
        pack = _build_pack_from_args(args)

    system, user = audit_claim_lib.build_audit_prompt(pack)

    if args.show_prompt or args.dry_run:
        print("=== system ===", file=sys.stderr)
        print(system, file=sys.stderr)
        print("=== user ===", file=sys.stderr)
        print(user, file=sys.stderr)

    if args.dry_run:
        # Approximation matches kb_summarize's CJK-heavy assumption: ~1
        # token / char.
        in_chars = len(system) + len(user)
        print(json.dumps({
            "dry_run": True,
            "in_chars": in_chars,
            "in_tokens_est": in_chars,
            "out_tokens_est": 200,
            "pack_summary": {
                "stages": len(pack.candidate_stages),
                "handbook_sections": len(pack.handbook),
                "unresolved": len(pack.unresolved),
            },
        }, ensure_ascii=False, indent=2))
        return 0

    if args.no_archive:
        archive_dir = None
    elif args.archive_dir:
        archive_dir = args.archive_dir
    else:
        archive_dir = try_get_value("llm_archive_path", "llm_archive")
    set_llm_archive_dir(archive_dir)

    client, backend = build_client_from_args(args)

    verdict = audit_claim_lib.audit_claim(
        pack, client, model=args.model or None, backend_label=backend
    )

    print(json.dumps({
        "verdict": serialize_for_json(verdict),
        "pack_summary": {
            "char_id": pack.char_id,
            "char_name": pack.char_name,
            "stages": [(s.event_id, s.stage_idx, s.stage_name) for s in pack.candidate_stages],
            "handbook_sections": [(h.char_id, h.section) for h in pack.handbook],
            "claimed_source_raw": pack.claimed_source.raw if pack.claimed_source else None,
            "budget": pack.budget,
        },
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

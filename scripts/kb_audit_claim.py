"""Audit a single wiki claim — one LLM verdict on a frozen source pack.

The gate-style usage: build the pack first (`kb_source_pack`), review
it, *then* pay for the LLM verdict. Or pass `--claim` / `--char-id` /
`--citation` directly to do both in one shot (the pack is rebuilt
fresh — no caching).

Examples:

    # one-shot
    .venv/bin/python -m scripts.kb_audit_claim \\
        --claim "她仅凭书刀便令整座玉门瞬间断电" \\
        --char-id char_010_chen \\
        --citation "（出自：干员档案/赤刃明霄陈）"

    # frozen pack
    .venv/bin/python -m scripts.kb_source_pack ... > /tmp/pack.json
    # (inspect /tmp/pack.json)
    .venv/bin/python -m scripts.kb_audit_claim --pack-file /tmp/pack.json

    # cost estimate, no LLM
    .venv/bin/python -m scripts.kb_audit_claim --claim ... --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, fields, is_dataclass
from pathlib import Path
from typing import Optional

from libs.bases import set_llm_archive_dir, try_get_value
from libs.kb import audit_claim as audit_claim_lib
from libs.kb import paths, query, source_pack
from libs.llm_clients import make_client


def _build_client(args: argparse.Namespace):
    """Mirrors `kb_summarize._build_client` — same precedence rules so
    a keys.json that works for one bake works for the auditor too."""
    backend = args.llm or try_get_value("llm_backend", "cli")

    def _resolve_model(specific_key: str) -> Optional[str]:
        return args.model or try_get_value(specific_key)

    if backend == "cli":
        kwargs = {}
        cli_path = try_get_value("gemini_cli_path")
        if cli_path:
            kwargs["cli_path"] = cli_path
        model = _resolve_model("llm_model")
        if model:
            kwargs["default_model"] = model
        return make_client("cli", **kwargs), backend

    if backend == "gai":
        from google import genai  # type: ignore[import-not-found]

        api_key = try_get_value("genai_api_key")
        if not api_key:
            raise SystemExit("--llm gai requires `genai_api_key` in keys.json")
        kwargs = {"gai_client": genai.Client(api_key=api_key)}
        model = _resolve_model("gai_model")
        if model:
            kwargs["default_model"] = model
        return make_client("gai", **kwargs), backend

    if backend == "claude":
        kwargs = {}
        cli_path = try_get_value("claude_cli_path")
        if cli_path:
            kwargs["cli_path"] = cli_path
        model = _resolve_model("claude_model")
        if model:
            kwargs["default_model"] = model
        return make_client("claude", **kwargs), backend

    raise SystemExit(f"unknown --llm backend: {backend!r}")


def _serialize(obj):
    if is_dataclass(obj):
        return {k: _serialize(v) for k, v in asdict(obj).items()}
    if isinstance(obj, (list, tuple)):
        return [_serialize(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    return obj


def _load_pack_from_file(path: Path) -> source_pack.SourcePack:
    """Rebuild a SourcePack from its JSON dict. Keeps the recheck step
    cheap (no KB reload) when the agent has frozen a pack to disk and
    wants the auditor to consume *exactly* that material."""
    raw = json.loads(path.read_text(encoding="utf-8"))

    def _rebuild(cls, d):
        kwargs = {}
        for f in fields(cls):
            v = d.get(f.name)
            if v is None:
                kwargs[f.name] = None
                continue
            if f.name == "candidate_stages":
                kwargs[f.name] = tuple(source_pack.StageRef(**x) for x in v)
            elif f.name == "handbook":
                kwargs[f.name] = tuple(source_pack.HandbookSection(**x) for x in v)
            elif f.name == "relation_hints":
                kwargs[f.name] = tuple(source_pack.RelationHint(**x) for x in v)
            elif f.name == "unresolved":
                kwargs[f.name] = tuple(source_pack.UnresolvedRef(**x) for x in v)
            elif f.name == "claimed_source":
                hints = tuple(source_pack.ResolvedHint(**h) for h in v.get("hints", []))
                kwargs[f.name] = source_pack.ClaimedSourceParse(raw=v["raw"], hints=hints)
            elif f.name in ("char_aliases", "char_family", "warnings"):
                kwargs[f.name] = tuple(v)
            else:
                kwargs[f.name] = v
        return cls(**kwargs)

    return _rebuild(source_pack.SourcePack, raw)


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
    return source_pack.build_source_pack(
        kb,
        claim=args.claim,
        char_id=args.char_id or None,
        citation=args.citation or None,
        max_stages=args.max_stages,
        max_stage_chars=args.max_stage_chars,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)

    src = parser.add_argument_group("source pack (one of --claim or --pack-file)")
    src.add_argument("--claim", default="", help="The claim to ground.")
    src.add_argument("--char-id", default="", help="Anchor char for the pack.")
    src.add_argument("--citation", default="", help="Raw wiki cite string.")
    src.add_argument("--pack-file", default="",
                     help="Path to a frozen source_pack JSON (alternative to "
                     "rebuilding from --claim).")

    parser.add_argument("--max-stages", type=int, default=source_pack.DEFAULT_MAX_STAGES)
    parser.add_argument("--max-stage-chars", type=int, default=source_pack.DEFAULT_MAX_STAGE_CHARS)

    parser.add_argument("--llm", choices=["cli", "gai", "claude"], default="")
    parser.add_argument("--model", default="")

    parser.add_argument("--dry-run", action="store_true",
                        help="Build the prompt + print the would-be cost; no LLM call.")
    parser.add_argument("--show-prompt", action="store_true",
                        help="Print the user prompt before the verdict JSON.")

    parser.add_argument("--archive-dir", default="")
    parser.add_argument("--no-archive", action="store_true")
    parser.add_argument("--kb-root", default="")
    parser.add_argument("--summaries-root", default="")

    args = parser.parse_args()

    if args.pack_file and args.claim:
        parser.error("--pack-file and --claim are mutually exclusive.")
    if not args.pack_file and not args.claim:
        parser.error("either --pack-file or --claim is required.")

    if args.pack_file:
        pack = _load_pack_from_file(Path(args.pack_file))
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

    client, backend = _build_client(args)

    verdict = audit_claim_lib.audit_claim(
        pack, client, model=args.model or None, backend_label=backend
    )

    print(json.dumps({
        "verdict": _serialize(verdict),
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

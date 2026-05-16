"""Cross-page consistency probe — surface adversarial questions (no LLM).

Three deterministic seeds (see `libs.kb.consistency`):

  * `shared_named_entity_drift` — names mentioned in <相关角色> on ≥2
    char_v3 pages (shu vs nian on Sui rank/family).
  * `hinted_relation_over_id` — relation rows with tail=null (hint or
    bake-ambiguous) (TC-1 黍/弟弟 vector).
  * `sibling_card_conflict` — family_of edges with disagreeing card
    fields (nationId / 种族 / 出身地 / 生日).

Output is one JSON document by default; pass ``--markdown`` for the
report format the ``audit-wiki-page`` skill consumes.

Examples:

    .venv/bin/python -m scripts.kb_consistency                       # full corpus
    .venv/bin/python -m scripts.kb_consistency --char char_2025_shu  # neighbourhood
    .venv/bin/python -m scripts.kb_consistency --seed shared_named_entity_drift
    .venv/bin/python -m scripts.kb_consistency --markdown            # human-readable
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Iterable, Optional

from libs.bases import try_get_value
from libs.kb import consistency, paths, query
from libs.kb._io import serialize_for_json


def _resolve_char_v3_root(arg: Optional[str]) -> Path:
    """Locate ``<lore_wiki_path>/data/char_v3`` from explicit arg, then
    keys.json, then the conventional sibling-repo layout. Exits with a
    clear hint when none of them resolve to a real directory."""
    if arg:
        return Path(arg)
    wiki_root = try_get_value("lore_wiki_path")
    if wiki_root:
        return Path(wiki_root) / "data" / "char_v3"
    return Path.cwd().parent / "arknights_lore_wiki" / "data" / "char_v3"


def _expand_only(args_chars: list[str], args_alters: bool, kb: query.KB) -> Optional[set[str]]:
    """Resolve ``--char`` flags into a set of char_v3 stems. ``--alters``
    expands each into its operator-family siblings (chen → chen2/chen3)
    so probes around a single operator pick up the alter pages too."""
    if not args_chars:
        return None
    out: set[str] = set()
    for cid in args_chars:
        out.add(cid)
        if args_alters:
            for alter in query.char_alters(kb, cid):
                out.add(alter.char_id)
    return out


def _render_markdown(report: consistency.ProbeReport) -> str:
    lines: list[str] = []
    lines.append("# Consistency probe\n")
    summary = consistency.summarize_report(report)
    lines.append(
        f"- seeds: shared={summary['shared_named_entity_drift']} "
        f"hint={summary['hinted_relation_over_id']} "
        f"card={summary['sibling_card_conflict']} "
        f"(total {summary['total']})\n"
    )
    for seed_name, items in (
        ("shared_named_entity_drift", report.shared_named_entity_drift),
        ("hinted_relation_over_id", report.hinted_relation_over_id),
        ("sibling_card_conflict", report.sibling_card_conflict),
    ):
        lines.append(f"\n## {seed_name} ({len(items)})\n")
        if not items:
            lines.append("_(none)_\n")
            continue
        for q in items:
            lines.append(f"### [{q.severity}] {q.code}\n")
            lines.append(f"{q.message}\n")
            lines.append("**Pages:**\n")
            for p in q.pages:
                lines.append(f"- `{p}`\n")
            lines.append("**Evidence:**\n```json\n")
            lines.append(json.dumps(q.evidence, ensure_ascii=False, indent=2))
            lines.append("\n```\n")
            lines.append("**Suggested source_pack call:**\n```json\n")
            lines.append(json.dumps(q.suggested_source_pack, ensure_ascii=False, indent=2))
            lines.append("\n```\n")
    return "".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--kb-root", default="")
    ap.add_argument("--char-v3-root", default="",
                    help="Override the char_v3 wiki root. Defaults to "
                         "keys.json `lore_wiki_path`/data/char_v3.")
    ap.add_argument("--char", action="append", default=[],
                    help="Restrict to this char_v3 stem (repeatable). "
                         "Default: walk every page.")
    ap.add_argument("--alters", action="store_true",
                    help="Expand each --char into its alters (chen → chen2/chen3).")
    ap.add_argument("--seed", action="append", default=[],
                    choices=[
                        "shared_named_entity_drift",
                        "hinted_relation_over_id",
                        "sibling_card_conflict",
                    ],
                    help="Restrict to these seeds (repeatable). Default: all.")
    ap.add_argument("--head", action="append", default=[],
                    help="Restrict seed 1 to names that appear on this "
                         "char_v3 stem (repeatable). Without this flag a "
                         "full-corpus run flags 900+ shared-name candidates.")
    ap.add_argument("--max-pages-per-name", type=int,
                    default=consistency.DEFAULT_MAX_PAGES_PER_NAME,
                    help=f"Seed 1 cap: skip names appearing on more than "
                         f"this many pages (default "
                         f"{consistency.DEFAULT_MAX_PAGES_PER_NAME}). Set "
                         f"0 or a negative to disable.")
    ap.add_argument("--markdown", action="store_true",
                    help="Emit a human-readable markdown report "
                         "(default: JSON for downstream tools).")
    args = ap.parse_args()

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    if not kb_root.is_dir():
        sys.exit(
            f"kb_consistency: kb root {kb_root} not found — "
            "run `python -m scripts.kb_build` first"
        )
    kb = query.load_kb(kb_root)

    char_v3_root = _resolve_char_v3_root(args.char_v3_root or None)
    only = _expand_only(args.char, args.alters, kb)
    pages = consistency.load_char_v3_pages(char_v3_root, only=only)
    if only is not None and not pages:
        print(
            f"kb_consistency: no char_v3 page matched {sorted(only)} under {char_v3_root}",
            file=sys.stderr,
        )

    seeds: Optional[Iterable[consistency.Seed]] = args.seed or None
    head_pages: Optional[list[str]] = None
    head_char_ids: Optional[list[str]] = None
    if args.head:
        head_set = set(args.head)
        head_pages = [p for p in pages if Path(p).stem in head_set]
        # The CLI accepts wiki stems (`char_2025_shu`); the relations
        # bake keys on char_ids. For playable operators they're the
        # same string. Plumb both through so seeds 2/3 also scope.
        head_char_ids = list(head_set)
    max_per_name = args.max_pages_per_name if args.max_pages_per_name > 0 else 10**9
    report = consistency.run_consistency_probe(
        pages, kb, seeds=seeds,
        head_pages=head_pages,
        head_char_ids=head_char_ids,
        max_pages_per_name=max_per_name,
    )

    if args.markdown:
        sys.stdout.write(_render_markdown(report))
        return 0

    payload = {
        "char_v3_root": str(char_v3_root),
        "pages_walked": len(pages),
        "summary": consistency.summarize_report(report),
        "shared_named_entity_drift": [
            serialize_for_json(q) for q in report.shared_named_entity_drift
        ],
        "hinted_relation_over_id": [
            serialize_for_json(q) for q in report.hinted_relation_over_id
        ],
        "sibling_card_conflict": [
            serialize_for_json(q) for q in report.sibling_card_conflict
        ],
    }
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

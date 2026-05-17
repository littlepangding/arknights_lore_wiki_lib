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
import json
import sys
from pathlib import Path
from typing import Iterable, Optional

from libs.core.bases import try_get_value
from libs.kb import consistency, paths, query
from libs.kb._io import serialize_for_json
from libs.kb.query import _operator_slug_root


def _resolve_char_v3_root(arg: Optional[str]) -> Path:
    """Locate ``<lore_wiki_path>/data/char_v3`` from explicit arg, then
    keys.json's `lore_wiki_path`. Exits with a clear hint if neither
    resolves — better than a silent fallback to a hard-coded sibling
    layout that may not match the user's checkout."""
    if arg:
        return Path(arg)
    wiki_root = try_get_value("lore_wiki_path")
    if wiki_root:
        return Path(wiki_root) / "data" / "char_v3"
    sys.exit(
        "kb_consistency: char_v3 root unresolved — pass --char-v3-root or "
        "set `lore_wiki_path` in keys.json"
    )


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
    """Markdown view of the probe report. Section blocks are separated
    by explicit blank entries in the line list (joined with `\\n`) so a
    future seed addition can't accidentally drop trailing whitespace
    and collapse two sections."""
    summary = consistency.summarize_report(report)
    lines: list[str] = [
        "# Consistency probe",
        "",
        f"- seeds: shared={summary['shared_named_entity_drift']} "
        f"hint={summary['hinted_relation_over_id']} "
        f"card={summary['sibling_card_conflict']} "
        f"(total {summary['total']})",
    ]
    for seed_name in consistency.SEEDS:
        items = report.by_seed.get(seed_name, [])
        lines.append("")
        lines.append(f"## {seed_name} ({len(items)})")
        if not items:
            lines.append("_(none)_")
            continue
        for q in items:
            lines.append("")
            lines.append(f"### [{q.severity}] {q.code}")
            lines.append(q.message)
            lines.append("")
            lines.append("**Pages:**")
            for p in q.pages:
                lines.append(f"- `{p}`")
            lines.append("")
            lines.append("**Evidence:**")
            lines.append("```json")
            lines.append(json.dumps(q.evidence, ensure_ascii=False, indent=2))
            lines.append("```")
            lines.append("")
            lines.append("**Suggested source_pack call:**")
            lines.append("```json")
            lines.append(json.dumps(q.suggested_source_pack, ensure_ascii=False, indent=2))
            lines.append("```")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--kb-root", default="")
    ap.add_argument("--char-v3-root", default="",
                    help="Override the char_v3 wiki root. Defaults to "
                         "keys.json `lore_wiki_path`/data/char_v3.")
    ap.add_argument("--char", action="append", default=[],
                    help="Restrict the pages walked to this char_v3 stem "
                         "(repeatable). Default: walk every page.")
    ap.add_argument("--alters", action="store_true",
                    help="Expand each --char into its alters (chen → chen2/chen3).")
    ap.add_argument("--seed", action="append", default=[],
                    choices=list(consistency.SEEDS),
                    help="Restrict to these seeds (repeatable). Default: all.")
    ap.add_argument("--head", action="append", default=[],
                    help="Scope every seed to this char_v3 stem (repeatable). "
                         "Seed 1 keeps only names mentioned on this page; "
                         "seeds 2/3 keep only relation rows where this id is "
                         "the head (or, for seed 3, head OR tail). Treated "
                         "as a char_id for the relation scopes — works for "
                         "playable operators (stem == char_id). Without "
                         "--head a full-corpus run emits 900+ shared-name "
                         "candidates + dozens of card conflicts.")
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
    head_set: Optional[set[str]] = set(args.head) if args.head else None
    # `--head` does NOT narrow the page walk: seed 1 needs the full
    # corpus to detect cross-page name drift (its `head_pages` filter
    # keeps only names that appear on the head, but the comparison
    # itself spans every page that mentions the name). Use `--char`
    # explicitly to scope the page set.
    pages = consistency.load_char_v3_pages(char_v3_root, only=only)
    if only is not None and not pages:
        print(
            f"kb_consistency: no char_v3 page matched {sorted(only)} under {char_v3_root}",
            file=sys.stderr,
        )

    head_pages: Optional[list[str]] = None
    head_char_ids: Optional[list[str]] = None
    degraded_seeds: dict[str, str] = {}
    if head_set is not None:
        head_pages = [p for p in pages if Path(p).stem in head_set]
        # Stems and char_ids match for playable operators; degraded
        # when a --head value doesn't look like one (NPC stems are
        # `extended_char_*` and don't match `char_*` relation keys).
        # `char_<digits>_<slug>` stems have a row in `kb.relations`;
        # `extended_char_*` NPC stems do not and produce silent no-ops
        # for the relation-scoped seeds.
        non_char_id_heads = sorted(
            stem for stem in head_set if _operator_slug_root(stem) is None
        )
        if non_char_id_heads:
            reason = (
                f"--head includes non-char_id stems "
                f"({', '.join(non_char_id_heads)}); these have no "
                f"relation-bake row to filter on"
            )
            # Explicit per-seed degradation messaging so 0 findings on
            # seeds 2/3 are distinguishable from "the probe ran and
            # found nothing." Otherwise an NPC `--head` silently
            # produces a clean-looking 0-finding report.
            for seed_name in ("hinted_relation_over_id", "sibling_card_conflict"):
                degraded_seeds[seed_name] = reason
                print(
                    f"kb_consistency: seed={seed_name}: skipped "
                    f"(requires char_id-shape stem) — {reason}",
                    file=sys.stderr,
                )
        head_char_ids = sorted(head_set)

    seeds: Optional[Iterable[consistency.Seed]] = args.seed or None
    max_per_name: Optional[int] = (
        args.max_pages_per_name if args.max_pages_per_name > 0 else None
    )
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
        "degraded_seeds": degraded_seeds,
        **{
            seed_name: [serialize_for_json(q) for q in report.by_seed.get(seed_name, [])]
            for seed_name in consistency.SEEDS
        },
    }
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Free-form name → assembled dossier. No LLM call.

The read-path companion to `kb.audit_claim --name`. Takes a free-form
name, alias, or id; resolves through the entity registry; and dumps
the source pack as JSON (default) or a navigation-friendly markdown
summary (`--md`). Agents use this to inspect what the KB knows about
a character before deciding whether to spend on an LLM verdict.

Examples:

    .venv/bin/python -m scripts.kb.lookup 作家
    .venv/bin/python -m scripts.kb.lookup 作家 --md
    .venv/bin/python -m scripts.kb.lookup 作家 --claim "作家讲述塔拉的故事"
    .venv/bin/python -m scripts.kb.lookup char_010_chen
    .venv/bin/python -m scripts.kb.lookup ent_dab856

Resolution order: direct id hit → alias index → fuzzy (TBD). Ambiguous
names exit 2 with all candidates listed so the caller can pick one.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from libs.kb import paths, query, source_pack


def _render_markdown(pack: source_pack.SourcePack) -> str:
    """A scannable read-path summary. JSON is the canonical envelope;
    markdown is for human inspection. Keeps the entity envelope, top-N
    appearances, dossier section sizes, and the first ~200 chars of
    each candidate stage. The pack JSON has the verbatim text."""
    lines: list[str] = []
    name = pack.entity_name or pack.char_name or "(unnamed)"
    eid = pack.entity_id or pack.char_id or "(no id)"
    etype = pack.entity_type or "?"
    lines.append(f"# {name} (`{eid}`, {etype})")
    if pack.entity_aliases or pack.char_aliases:
        aliases = pack.entity_aliases or pack.char_aliases
        lines.append(f"aliases: {', '.join(aliases)}")
    lines.append("")
    if pack.claim:
        lines.append(f"claim: {pack.claim!r}")
        lines.append("")
    if pack.curated_dossier:
        lines.append("## Curated dossier")
        for d in pack.curated_dossier:
            lines.append(f"- **{d.section}**: {d.char_count} chars, {d.line_count} lines")
        lines.append("")
    if pack.handbook:
        lines.append("## Handbook (operator)")
        for h in pack.handbook:
            lines.append(f"- {h.char_id} / **{h.section}**: {h.char_count} chars")
        lines.append("")
    if pack.entity_appearances:
        lines.append(f"## Appearances ({len(pack.entity_appearances)})")
        for a in pack.entity_appearances[:20]:
            ev = f"{a.event_name or a.event_id} (`{a.event_id}`"
            if a.stage_idx is not None:
                ev += f", stage {a.stage_idx}"
            ev += ")"
            aliases = ", ".join(a.matched_aliases) if a.matched_aliases else "-"
            lines.append(f"- {ev} — matched: {aliases}")
        if len(pack.entity_appearances) > 20:
            lines.append(f"- … and {len(pack.entity_appearances) - 20} more")
        lines.append("")
    if pack.candidate_stages:
        lines.append("## Candidate stages")
        for s in pack.candidate_stages:
            head = f"- **{s.event_name or s.event_id} #{s.stage_idx}**"
            if s.stage_name:
                head += f" `{s.stage_name}`"
            head += f" overlap={s.overlap_score} ({s.char_count} chars"
            if s.truncated:
                head += ", truncated"
            head += ")"
            lines.append(head)
            preview = s.text[:200].replace("\n", " ")
            lines.append(f"  > {preview}…")
        lines.append("")
    if pack.unresolved:
        lines.append("## Unresolved")
        for u in pack.unresolved:
            lines.append(f"- {u.surface} ({u.context}): {u.reason}")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "target",
        help="Free-form name / alias / id (operator char_*, ent_*, "
        "or extended_char_* wiki stem).",
    )
    parser.add_argument(
        "--claim",
        default="",
        help="Optional claim string; when set, candidate stages are "
        "overlap-ranked against it. Without a claim, stages come back "
        "in deterministic appearance order.",
    )
    parser.add_argument("--md", action="store_true",
                        help="Render a markdown navigation summary instead of JSON.")
    parser.add_argument(
        "--max-stages", type=int, default=source_pack.DEFAULT_MAX_STAGES,
        help=f"Stage chunk cap (default {source_pack.DEFAULT_MAX_STAGES}).",
    )
    parser.add_argument(
        "--max-stage-chars", type=int, default=source_pack.DEFAULT_MAX_STAGE_CHARS,
        help=f"Per-stage char cap (default {source_pack.DEFAULT_MAX_STAGE_CHARS}).",
    )
    parser.add_argument("--kb-root", default="",
                        help=f"KB root. Defaults to ./{paths.KB_DIRNAME}.")
    parser.add_argument("--summaries-root", default="",
                        help=f"Summaries root. Defaults to ./{paths.SUMMARIES_DIRNAME}.")
    args = parser.parse_args()

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    if not kb_root.is_dir():
        sys.exit(f"kb_lookup: kb root {kb_root} not found — run scripts.kb.build first")
    sumroot: Path | None = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    if sumroot is not None and not sumroot.is_dir():
        sumroot = None
    kb = query.load_kb(kb_root, sumroot)

    r = query.resolve_name(kb, args.target)
    if r.kind == "ambiguous":
        sys.stderr.write(
            f"kb_lookup: {args.target!r} is ambiguous; pick one and rerun:\n"
        )
        for cid in r.candidates:
            row = kb.entities_by_id.get(cid) or {}
            sys.stderr.write(
                f"  {cid}  ({row.get('entity_type', '?')}: "
                f"{row.get('name', '?')})\n"
            )
        sys.exit(2)
    if r.kind == "missing":
        sys.exit(f"kb_lookup: {args.target!r} not in entity registry")

    pack = source_pack.build_source_pack(
        kb,
        claim=args.claim,
        entity_id=r.entity_id,
        max_stages=args.max_stages,
        max_stage_chars=args.max_stage_chars,
    )
    if args.md:
        print(_render_markdown(pack))
    else:
        print(json.dumps(source_pack.to_json_dict(pack), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""End-to-end audit of one wiki page — either `char_v3/<file>.txt`
or `stories/<event_id>.txt`. Target kind is auto-detected from the
path, or set explicitly with `--kind char|story`.

Char path (six passes):
  1. tags                     (code)
  2. xref                     (code)
  3. entity_diff              (code)
  4. card_check               (code, informational)
  5. relation_navigation      (code, informational)
  6. claim_grounding via B2   (LLM — one call per parsed `<剧情高光>` /
                               `<战斗表现>` / `<trivia>` / `<详细介绍>` claim)

Story path (four passes):
  1. tags                     (code)
  2. event                    (code; `<ID>` must resolve)
  3. story_omission           (code; speakers in event stages absent
                               from `<关键人物>` + `<角色剧情概括>`
                               + the page haystack — Signal 1)
  4. claim_grounding via B2   (LLM — one call per parsed `<剧情高光>`
                               claim, source-pack anchored on the event)

The code passes are free; the final pass is the recurring spend. Use
`--max-claims N` (default 50) to cap how many claims go to the LLM
per run, and `--dry-run` to see what *would* be called without paying.

Hash-gated manifest at `tmp/audit/manifest.json`: if the wiki file's
SHA-256 hasn't changed since the last successful run, the next call
is a no-op (re-run with `--force` to override).

Examples:

    # full audit of a char wiki (LLM hits)
    .venv/bin/python -m scripts.kb.audit_wiki \\
        --target ../arknights_lore_wiki/data/char_v3/char_010_chen.txt

    # audit a story wiki (kind auto-detected from `data/stories/`)
    .venv/bin/python -m scripts.kb.audit_wiki \\
        --target ../arknights_lore_wiki/data/stories/act12side.txt

    # explicit kind (useful when target lives outside the wiki tree)
    .venv/bin/python -m scripts.kb.audit_wiki --target ... --kind story

    # what would I pay for?
    .venv/bin/python -m scripts.kb.audit_wiki --target ... --dry-run

    # deterministic only — skip LLM grounding entirely
    .venv/bin/python -m scripts.kb.audit_wiki --target ... --no-llm

    # cap LLM spend
    .venv/bin/python -m scripts.kb.audit_wiki --target ... --max-claims 5
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from libs.core.bases import set_llm_archive_dir, try_get_value
from libs.kb import (
    audit_claim as audit_claim_lib,
    audit_wiki,
    paths,
    query,
    source_pack as source_pack_lib,
)
from libs.kb._io import atomic_write_json, atomic_write_text, read_json_or, serialize_for_json
from libs.core.llm_clients import add_llm_args, build_client_from_args


AUDIT_OUTPUT_ROOT = Path("tmp/audit")
MANIFEST_NAME = "manifest.json"

# Bumped when source_pack, audit_wiki, or audit_claim ship a behavioural
# change that should invalidate prior cache entries. The hash is part of
# the cache key, so re-runs after a code change re-evaluate from scratch
# without needing `--force`.
PACK_LAYER_VERSION = 3


def _detect_kind(target_path: Path) -> str:
    """Auto-detect target kind from the wiki path. `data/stories/...`
    → story; `data/char_v3/...` → char. When neither marker matches,
    fall back to char (the long-stable default). Caller can override
    via `--kind`."""
    parts = target_path.parts
    if "stories" in parts:
        return "story"
    if "char_v3" in parts:
        return "char"
    return "char"


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run_signature(args, kind: str) -> str:
    """The combined run identity that the cache keys on. Same source +
    same flags + same code version + same target kind → cache hit;
    otherwise invalidate. Order-stable string so a manifest written by
    the same binary matches a re-run.

    The signature deliberately uses the *explicit args* the user passed
    rather than the resolved backend/model defaults — that way the same
    command line always produces the same signature regardless of which
    binary first wrote the entry. A code-level default change is the
    job of `PACK_LAYER_VERSION`."""
    parts = [
        f"pack_layer={PACK_LAYER_VERSION}",
        f"kind={kind}",
        f"mode={'dry-run' if args.dry_run else ('no-llm' if args.no_llm else 'llm')}",
        f"llm={args.llm or ''}",
        f"model={args.model or ''}",
        f"max_claims={args.max_claims}",
        f"max_stages={args.max_stages}",
        f"max_stage_chars={args.max_stage_chars}",
    ]
    return "|".join(parts)


def _now_stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _load_manifest(root: Path) -> dict:
    return read_json_or(root / MANIFEST_NAME, {"version": 1, "pages": {}})


def _save_manifest(root: Path, manifest: dict) -> None:
    manifest["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    atomic_write_json(root / MANIFEST_NAME, manifest)


@contextmanager
def _manifest_lock(root: Path) -> Iterator[None]:
    """Serialise the read-modify-write on `manifest.json` across
    concurrent audit processes. Without this, two parallel runs each
    load the manifest, add their own page entry, and the later writer
    drops the earlier writer's row. The lock file is a sibling
    (`manifest.json.lock`) so it doesn't pollute the manifest itself."""
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / (MANIFEST_NAME + ".lock")
    with open(lock_path, "w") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _commit_page_entry(root: Path, page_key: str, entry: dict) -> None:
    """Insert a single page's entry under the lock. The full audit work
    runs unlocked; only this final read-modify-write is serialised."""
    with _manifest_lock(root):
        manifest = _load_manifest(root)
        manifest.setdefault("pages", {})[page_key] = entry
        _save_manifest(root, manifest)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True,
                        help="Path to a wiki page: char_v3/<file>.txt or stories/<event_id>.txt.")
    parser.add_argument(
        "--kind", choices=["char", "story", "auto"], default="auto",
        help="Wiki kind. Default `auto` detects from path "
             "(stories/ → story; char_v3/ → char).",
    )
    parser.add_argument("--kb-root", default="")
    parser.add_argument("--summaries-root", default="")
    parser.add_argument("--output-root", default=str(AUDIT_OUTPUT_ROOT),
                        help=f"Where to write reports + manifest. Default {AUDIT_OUTPUT_ROOT}.")

    parser.add_argument("--max-claims", type=int, default=50,
                        help="Cap LLM claim_grounding calls per run.")
    parser.add_argument("--max-stages", type=int,
                        default=source_pack_lib.DEFAULT_MAX_STAGES)
    parser.add_argument("--max-stage-chars", type=int,
                        default=source_pack_lib.DEFAULT_MAX_STAGE_CHARS)

    parser.add_argument("--no-llm", action="store_true",
                        help="Skip the LLM claim_grounding pass — deterministic only.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Run deterministic passes + report what LLM calls would happen.")
    parser.add_argument("--force", action="store_true",
                        help="Re-run even if the wiki file's hash matches the cached run.")

    add_llm_args(parser)

    args = parser.parse_args()

    target_path = Path(args.target).resolve()
    if not target_path.is_file():
        sys.exit(f"kb_audit_wiki: target {target_path} not found")
    text = target_path.read_text(encoding="utf-8")
    source_hash = _hash_text(text)

    output_root = Path(args.output_root)
    output_root.mkdir(parents=True, exist_ok=True)

    manifest = _load_manifest(output_root)
    pages = manifest.setdefault("pages", {})
    page_key = target_path.name
    cached = pages.get(page_key, {})

    # Kind dispatch is needed before signature computation so a char →
    # story rerun on a same-name page (rare; defensive) invalidates the
    # cache. Detection itself doesn't touch the KB, just the path.
    kind = args.kind if args.kind != "auto" else _detect_kind(target_path)

    # The signature folds source_hash + kind + mode/backend/model/limits
    # + a code-layer version into the cache key so a `--dry-run` entry
    # doesn't satisfy a follow-up `--llm` invocation (the old shape
    # hashed wiki content only and silently cache-hit, skipping the
    # LLM call).
    current_signature = _run_signature(args, kind)
    if (
        not args.force
        and not args.dry_run
        and cached.get("source_hash") == source_hash
        and cached.get("signature") == current_signature
        and cached.get("claims_audited", -1) >= cached.get("claims_total", 0)
    ):
        print(
            f"kb_audit_wiki: {page_key} cached (hash matches {cached.get('last_run')}, "
            f"signature matches, "
            f"{cached.get('claims_audited')}/{cached.get('claims_total')} verdicts) — "
            f"re-run with --force to override.",
            file=sys.stderr,
        )
        print(f"  report: {cached.get('report_path', '?')}", file=sys.stderr)
        return 0
    if (
        not args.force
        and not args.dry_run
        and cached.get("source_hash") == source_hash
        and cached.get("signature") != current_signature
        and cached.get("signature")
    ):
        print(
            f"kb_audit_wiki: {page_key} cached run had a different signature; "
            f"re-running with current flags.",
            file=sys.stderr,
        )

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    if not kb_root.is_dir():
        sys.exit(f"kb_audit_wiki: kb root {kb_root} not found")
    summaries_root: Optional[Path] = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    if summaries_root is not None and not summaries_root.is_dir():
        summaries_root = None
    kb = query.load_kb(kb_root, summaries_root)

    if kind == "story":
        story_wiki = audit_wiki.parse_story_wiki(target_path, text)
        findings = audit_wiki.run_story_deterministic_passes(story_wiki, kb)
        summary = audit_wiki.summarize_findings(findings)
        claims = audit_wiki.all_story_claims(story_wiki)
        wiki = None  # disambiguates downstream conditional branches
    else:
        wiki = audit_wiki.parse_wiki(target_path, text)
        findings = audit_wiki.run_deterministic_passes(wiki, kb)
        summary = audit_wiki.summarize_findings(findings)
        claims = audit_wiki.all_claims(wiki)
        story_wiki = None

    print(f"kb_audit_wiki: {page_key} (kind={kind})")
    if kind == "story":
        print(f"  event_id={story_wiki.event_id} 活动名称={story_wiki.name}")
    else:
        print(f"  char_id={wiki.char_id} 名称={wiki.name}")
    print(f"  deterministic findings: {summary['total']} "
          f"({summary['by_severity']['error']}e / "
          f"{summary['by_severity']['warn']}w / "
          f"{summary['by_severity']['info']}i)")
    print(f"  claims parsed: {len(claims)}; "
          f"would-audit: {min(len(claims), args.max_claims)}")

    backend_label: Optional[str] = None
    model_label: Optional[str] = None
    verdict_rows: list[dict] = []

    if args.no_llm or args.dry_run:
        # Skip source_pack construction entirely — packs are only consumed
        # by the LLM grounding step. Each pack involves stage selection +
        # handbook reads; on a 20-claim page that's real wasted work for
        # dry-run/no-llm (which is also Step 2 of the audit-wiki-page skill).
        skip_reason = "no-llm" if args.no_llm else "dry-run"
        for c in claims:
            verdict_rows.append({
                "claim": c,
                "verdict": None,
                "skipped_reason": skip_reason,
            })
    else:
        if args.no_archive:
            archive_dir = None
        elif args.archive_dir:
            archive_dir = args.archive_dir
        else:
            archive_dir = try_get_value("llm_archive_path", "llm_archive")
        set_llm_archive_dir(archive_dir)

        client, backend = build_client_from_args(args)
        backend_label = backend
        model_label = args.model or client.default_model

        if kind == "story":
            # Story pages anchor on the event_id directly; the source pack
            # ranks the event's own stages by literal overlap against the
            # claim. No char/entity context to resolve.
            anchor_kwargs = {"event_id": story_wiki.event_id}
        else:
            # NPC pages (`extended_char_*`) carry the wiki stem as `<ID>`.
            # The stem is registered as a surface alias on the tier-C
            # entity row, so the resolver lifts it to an `ent_*` id and
            # the source-pack builder takes the non-operator branch.
            # Operators stay on the char_id path. Resolved once per page
            # — the value is the same for every claim on the page.
            resolved_anchor = query.resolve_name(kb, wiki.char_id)
            if resolved_anchor.kind == "resolved":
                anchor_kwargs = {"entity_id": resolved_anchor.entity_id}
            else:
                # Deterministic passes already flagged the underlying issue
                # via tag_check / xref; fall back to the legacy char_id path
                # so the LLM still gets *some* pack to ground against.
                anchor_kwargs = {"char_id": wiki.char_id}

        audited = 0
        for c in claims:
            if audited >= args.max_claims:
                verdict_rows.append({
                    "claim": c,
                    "verdict": None,
                    "skipped_reason": f"max-claims={args.max_claims}",
                })
                continue
            # Build the pack lazily — only for claims we actually audit.
            pack = source_pack_lib.build_source_pack(
                kb,
                claim=c.prose,
                citation=c.citation,
                max_stages=args.max_stages,
                max_stage_chars=args.max_stage_chars,
                **anchor_kwargs,
            )
            try:
                v = audit_claim_lib.audit_claim(
                    pack, client, model=args.model or None, backend_label=backend
                )
            except Exception as e:
                print(f"  ! claim {c.section}/{c.idx} LLM error: {e}", file=sys.stderr)
                verdict_rows.append({
                    "claim": c,
                    "verdict": None,
                    "skipped_reason": f"llm_error: {e}",
                })
                continue
            verdict_rows.append({"claim": c, "verdict": serialize_for_json(v)})
            audited += 1
            print(
                f"  · {c.section}/{c.idx}: {v.verdict}"
                f"{' (quote_not_in_pack)' if 'quote_not_in_pack' in v.parse_warnings else ''}"
            )

    timestamp_disp = dt.datetime.now().isoformat(timespec="seconds")
    if kind == "story":
        md = audit_wiki.render_story_report(
            story_wiki, findings, verdict_rows,
            timestamp=timestamp_disp,
            backend=backend_label,
            model=model_label,
        )
    else:
        md = audit_wiki.render_report(
            wiki, findings, verdict_rows,
            timestamp=timestamp_disp,
            backend=backend_label,
            model=model_label,
        )
    report_name = f"{target_path.stem}_{_now_stamp()}.md"
    report_path = output_root / report_name
    atomic_write_text(report_path, md)

    claims_audited = sum(1 for r in verdict_rows if r.get("verdict") is not None)
    verdict_breakdown: dict[str, int] = {}
    llm_errors = 0
    for r in verdict_rows:
        v = r.get("verdict")
        if v is None:
            if (r.get("skipped_reason") or "").startswith("llm_error"):
                llm_errors += 1
            continue
        verdict_breakdown[v["verdict"]] = verdict_breakdown.get(v["verdict"], 0) + 1

    if not args.dry_run:
        entry = {
            "source_hash": source_hash,
            "signature": current_signature,
            "kind": kind,
            "last_run": timestamp_disp,
            "report_path": str(report_path),
            "deterministic": summary,
            "claims_total": len(claims),
            "claims_audited": claims_audited,
            "verdict_breakdown": verdict_breakdown,
            "llm_errors": llm_errors,
            "backend": backend_label,
            "model": model_label,
        }
        # Re-load + insert under a file lock so parallel audit runs
        # don't drop each other's entries (the prior in-memory
        # `pages[page_key] = …; _save_manifest(manifest)` shape was
        # last-writer-wins across processes).
        _commit_page_entry(output_root, page_key, entry)
        pages[page_key] = entry

    # Loud summary so the user can tell at a glance whether the LLM
    # pass actually ran — `claims_parsed=0` with `--llm` set used to
    # exit 0 silently (a no-op audit masquerading as a clean report).
    llm_requested = not (args.no_llm or args.dry_run)
    if llm_requested and len(claims) == 0:
        print(
            "kb_audit_wiki: WARNING: 0 claims parsed; LLM grounding pass skipped. "
            "The wiki page's <剧情高光>/<战斗表现>/<trivia> sections may use a "
            "format `parse_claims` doesn't recognise. Inspect the page and add "
            "a fixture to tests/test_audit_wiki.py.",
            file=sys.stderr,
        )
    if llm_requested and len(claims) > 0 and claims_audited == 0:
        print(
            "kb_audit_wiki: WARNING: claims parsed but the LLM grounding pass "
            "produced zero verdicts (likely all LLM errors or budget=0). "
            f"llm_errors={llm_errors}.",
            file=sys.stderr,
        )
    breakdown_str = (
        ", ".join(f"{k}={v}" for k, v in sorted(verdict_breakdown.items()))
        or "-"
    )
    print(
        f"  summary: claims_parsed={len(claims)} claims_audited={claims_audited} "
        f"verdicts={{{breakdown_str}}} llm_errors={llm_errors}"
    )
    print(f"  report → {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

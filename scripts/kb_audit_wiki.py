"""End-to-end audit of one char_v3 wiki page.

Six passes:
  1. tags                     (code)
  2. xref                     (code)
  3. entity_diff              (code)
  4. card_check               (code, informational)
  5. relation_navigation      (code, informational)
  6. claim_grounding via B2   (LLM — one call per parsed claim)

The first five are free; the sixth is the recurring spend. Use
`--max-claims N` (default 10) to cap how many claims go to the LLM
per run, and `--dry-run` to see what *would* be called without paying.

Hash-gated manifest at `tmp/audit/manifest.json`: if the wiki file's
SHA-256 hasn't changed since the last successful run, the next call
is a no-op (re-run with `--force` to override).

Examples:

    # full audit (LLM hits)
    .venv/bin/python -m scripts.kb_audit_wiki \\
        --target ../arknights_lore_wiki/data/char_v3/char_010_chen.txt

    # what would I pay for?
    .venv/bin/python -m scripts.kb_audit_wiki --target ... --dry-run

    # deterministic only — skip LLM grounding entirely
    .venv/bin/python -m scripts.kb_audit_wiki --target ... --no-llm

    # cap LLM spend
    .venv/bin/python -m scripts.kb_audit_wiki --target ... --max-claims 5
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from libs.bases import set_llm_archive_dir, try_get_value
from libs.kb import (
    audit_claim as audit_claim_lib,
    audit_wiki,
    paths,
    query,
    source_pack as source_pack_lib,
)
from libs.kb._io import atomic_write_json, atomic_write_text, read_json_or
from libs.llm_clients import make_client


AUDIT_OUTPUT_ROOT = Path("tmp/audit")
MANIFEST_NAME = "manifest.json"


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _build_client(args: argparse.Namespace):
    """Mirror of `kb_summarize._build_client`."""
    backend = args.llm or try_get_value("llm_backend", "cli")

    def _resolve_model(key: str) -> Optional[str]:
        return args.model or try_get_value(key)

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


def _load_manifest(root: Path) -> dict:
    return read_json_or(root / MANIFEST_NAME, {"version": 1, "pages": {}})


def _save_manifest(root: Path, manifest: dict) -> None:
    manifest["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    atomic_write_json(root / MANIFEST_NAME, manifest)


def _verdict_dict(v) -> dict:
    """Plain-dict view of a ClaimVerdict — `asdict` recurses through
    the GroundingCite dataclass. Used both for the JSON dump and for
    the markdown renderer (it takes dicts)."""
    return asdict(v)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True,
                        help="Path to a char_v3/<file>.txt wiki page.")
    parser.add_argument("--kb-root", default="")
    parser.add_argument("--summaries-root", default="")
    parser.add_argument("--output-root", default=str(AUDIT_OUTPUT_ROOT),
                        help=f"Where to write reports + manifest. Default {AUDIT_OUTPUT_ROOT}.")

    parser.add_argument("--max-claims", type=int, default=10,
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

    parser.add_argument("--llm", choices=["cli", "gai", "claude"], default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--archive-dir", default="")
    parser.add_argument("--no-archive", action="store_true")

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

    if not args.force and cached.get("source_hash") == source_hash and not args.dry_run:
        print(
            f"kb_audit_wiki: {page_key} cached (hash matches {cached.get('last_run')}) — "
            f"re-run with --force to override.",
            file=sys.stderr,
        )
        print(f"  report: {cached.get('report_path', '?')}", file=sys.stderr)
        return 0

    kb_root = Path(args.kb_root) if args.kb_root else paths.default_kb_root()
    if not kb_root.is_dir():
        sys.exit(f"kb_audit_wiki: kb root {kb_root} not found")
    summaries_root: Optional[Path] = (
        Path(args.summaries_root) if args.summaries_root else paths.default_summaries_root()
    )
    if summaries_root is not None and not summaries_root.is_dir():
        summaries_root = None
    kb = query.load_kb(kb_root, summaries_root)

    wiki = audit_wiki.parse_wiki(target_path, text)
    findings = audit_wiki.run_deterministic_passes(wiki, kb)
    summary = audit_wiki.summarize_findings(findings)

    claims = audit_wiki.all_claims(wiki)

    # Build packs for every claim (no LLM cost).
    packs: list[tuple[audit_wiki.ParsedClaim, source_pack_lib.SourcePack]] = []
    for c in claims:
        pack = source_pack_lib.build_source_pack(
            kb,
            claim=c.prose,
            char_id=wiki.char_id,
            citation=c.citation,
            max_stages=args.max_stages,
            max_stage_chars=args.max_stage_chars,
        )
        packs.append((c, pack))

    print(f"kb_audit_wiki: {page_key}")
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
        for c, _p in packs:
            verdict_rows.append({
                "claim": c,
                "verdict": None,
                "skipped_reason": "no-llm" if args.no_llm else "dry-run",
            })
    else:
        if args.no_archive:
            archive_dir = None
        elif args.archive_dir:
            archive_dir = args.archive_dir
        else:
            archive_dir = try_get_value("llm_archive_path", "llm_archive")
        set_llm_archive_dir(archive_dir)

        client, backend = _build_client(args)
        backend_label = backend
        model_label = args.model or client.default_model

        audited = 0
        for c, pack in packs:
            if audited >= args.max_claims:
                verdict_rows.append({
                    "claim": c,
                    "verdict": None,
                    "skipped_reason": f"max-claims={args.max_claims}",
                })
                continue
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
            verdict_rows.append({"claim": c, "verdict": _verdict_dict(v)})
            audited += 1
            print(
                f"  · {c.section}/{c.idx}: {v.verdict}"
                f"{' (quote_not_in_pack)' if 'quote_not_in_pack' in v.parse_warnings else ''}"
            )

    timestamp_disp = dt.datetime.now().isoformat(timespec="seconds")
    md = audit_wiki.render_report(
        wiki, findings, verdict_rows,
        timestamp=timestamp_disp,
        backend=backend_label,
        model=model_label,
    )
    report_name = f"{target_path.stem}_{_now_stamp()}.md"
    report_path = output_root / report_name
    atomic_write_text(report_path, md)

    if not args.dry_run:
        pages[page_key] = {
            "source_hash": source_hash,
            "last_run": timestamp_disp,
            "report_path": str(report_path),
            "deterministic": summary,
            "claims_audited": sum(1 for r in verdict_rows if r.get("verdict") is not None),
            "claims_total": len(claims),
            "backend": backend_label,
            "model": model_label,
        }
        _save_manifest(output_root, manifest)

    print(f"  report → {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

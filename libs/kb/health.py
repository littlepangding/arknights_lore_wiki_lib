"""KB shape + staleness report. Pure code, no LLM.

Reads three manifests + a few JSONL counts and tells the agent (a) what's
present, (b) what's missing, (c) what's stale (raw content has changed
since the LLM bake recorded its hash). Consumed by `scripts/kb_health`
and — once Plan B lands — by `source_pack` to short-circuit when the
artifacts the pack relies on aren't there.

The hash-staleness check mirrors the contract baked into the summary +
relations runners: `(filename, text)` pairs sorted by filename, SHA-256.
If the canonical hash changes there, change it here too (the two must
agree or every event will look stale).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from libs.kb import paths


# Handbook section names used by the relation bake to compute char
# source_hash. Kept in sync with `libs.kb.relations_bake._HANDBOOK_SECTIONS`.
_HANDBOOK_SECTIONS: tuple[str, ...] = ("profile", "archive", "voice")


def _hash_pairs(items: Iterable[tuple[str, str]]) -> str:
    """Mirror of `libs.kb.summarize.hash_stage_texts`. Inlined to avoid
    pulling LLM-client imports into a deterministic module."""
    h = hashlib.sha256()
    for name, text in sorted(items, key=lambda x: x[0]):
        h.update(name.encode("utf-8"))
        h.update(b"\0")
        h.update(text.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _read_event_stage_texts(event_dir: Path, stages: list[dict]) -> list[tuple[str, str]]:
    return [
        (s["file"], (event_dir / s["file"]).read_text(encoding="utf-8"))
        for s in stages
    ]


def _read_char_handbook(kb_root: Path, char_id: str) -> list[tuple[str, str]]:
    cdir = paths.char_dir(kb_root, char_id)
    out: list[tuple[str, str]] = []
    for sec in _HANDBOOK_SECTIONS:
        p = cdir / f"{sec}.txt"
        if p.is_file():
            out.append((f"{sec}.txt", p.read_text(encoding="utf-8")))
    return out


def _count_jsonl_lines(path: Path) -> Optional[int]:
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def _load_json(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _list_subdirs(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir())


@dataclass
class HealthReport:
    kb_root: str
    summaries_root: Optional[str]
    relations_root: Optional[str]
    build: dict
    counts: dict
    by_family: dict
    staleness: dict


def collect(
    kb_root: Path,
    summaries_root: Optional[Path],
    relations_root: Optional[Path],
    *,
    check_staleness: bool = True,
) -> HealthReport:
    """Walk all three artifact trees and emit a structured report.

    `check_staleness=False` skips the hash recompute (≈O(events + chars)
    file reads). With it on, the report distinguishes:
      - `*_missing_*`   — raw chunks exist but no bake entry
      - `*_with_stale_*` — bake entry exists but its `source_hash` no
                           longer matches the raw chunks (re-bake needed)

    Manifests not yet built (Phase 5 / Phase 6 on a fresh checkout)
    produce empty bake sections rather than errors — `kb_summarize` /
    `kb_relations` create their own manifests on first run.
    """
    build = _load_json(paths.kb_manifest_path(kb_root)) or {}

    raw_event_ids = _list_subdirs(paths.events_root(kb_root))
    raw_char_ids = _list_subdirs(paths.chars_root(kb_root))

    summary_manifest = (
        _load_json(paths.summaries_manifest_path(summaries_root))
        if summaries_root is not None
        else None
    ) or {}
    relations_manifest = (
        _load_json(paths.relations_manifest_path(relations_root))
        if relations_root is not None
        else None
    ) or {}

    summarized_events: dict = summary_manifest.get("events", {})
    summarized_stages: dict = summary_manifest.get("stages", {})
    related_chars: dict = relations_manifest.get("chars", {})

    counts = {
        "events": len(raw_event_ids),
        "chars": len(raw_char_ids),
        "event_summaries": len(summarized_events),
        "stage_summaries": len(summarized_stages),
        "entities": _count_jsonl_lines(paths.entities_jsonl_path(kb_root)),
        "cooccurrence": _count_jsonl_lines(paths.cooccurrence_jsonl_path(kb_root)),
        "relations": _count_jsonl_lines(paths.relations_jsonl_path(kb_root)),
        "char_relation_files": len(related_chars),
    }

    events_missing_summary = sorted(set(raw_event_ids) - set(summarized_events))
    chars_missing_relations = sorted(set(raw_char_ids) - set(related_chars))

    events_with_stale_summary: list[str] = []
    chars_with_stale_relations: list[str] = []
    staleness_errors: list[str] = []

    if check_staleness:
        for eid in raw_event_ids:
            entry = summarized_events.get(eid)
            if entry is None:
                continue
            try:
                event_dir = paths.event_dir(kb_root, eid)
                event_json = json.loads(
                    (event_dir / "event.json").read_text(encoding="utf-8")
                )
                current = _hash_pairs(
                    _read_event_stage_texts(event_dir, event_json.get("stages", []))
                )
            except (OSError, json.JSONDecodeError, KeyError) as e:
                staleness_errors.append(f"event {eid}: {type(e).__name__}")
                continue
            if entry.get("source_hash") != current:
                events_with_stale_summary.append(eid)

        for cid in raw_char_ids:
            entry = related_chars.get(cid)
            if entry is None:
                continue
            try:
                current = _hash_pairs(_read_char_handbook(kb_root, cid))
            except OSError as e:
                staleness_errors.append(f"char {cid}: {type(e).__name__}")
                continue
            if entry.get("source_hash") != current:
                chars_with_stale_relations.append(cid)

    return HealthReport(
        kb_root=str(kb_root),
        summaries_root=str(summaries_root) if summaries_root else None,
        relations_root=str(relations_root) if relations_root else None,
        build={
            "manifest_present": bool(build),
            "build_timestamp": build.get("build_timestamp"),
            "source_data_version": build.get("source_data_version"),
            "clean_script_hash": build.get("clean_script_hash"),
        },
        counts=counts,
        by_family=build.get("events_by_family", {}),
        staleness={
            "checked": check_staleness,
            "events_missing_summary": events_missing_summary,
            "events_with_stale_summary": events_with_stale_summary,
            "chars_missing_relations": chars_missing_relations,
            "chars_with_stale_relations": chars_with_stale_relations,
            "errors": staleness_errors,
        },
    )

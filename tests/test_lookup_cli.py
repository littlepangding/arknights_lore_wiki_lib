"""Smoke tests for `scripts/kb/lookup.py` — the read-path CLI.

Verifies the three exit paths that callers depend on:
  - resolved → JSON or markdown body, exit 0
  - ambiguous → candidate list on stderr, exit 2
  - missing → error on stderr, exit non-zero (not 2)

Each test invokes the CLI as a subprocess against a fresh tiny KB so
the failure mode is "the CLI is broken," not "an indexer change drifted
the pack envelope."
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_minimal_kb(tmp_path: Path) -> Path:
    """Hand-build the smallest KB lookup needs: one operator, one
    discovered (tier D) entity, one ambiguous shared-name pair, and
    the entities.jsonl + name_to_entity_id index the resolver reads.
    """
    from libs.kb import paths

    kb_root = tmp_path / "kb"
    paths.events_root(kb_root).mkdir(parents=True, exist_ok=True)
    paths.chars_root(kb_root).mkdir(parents=True, exist_ok=True)
    paths.indexes_root(kb_root).mkdir(parents=True, exist_ok=True)

    # Char manifest for the operator — load_kb expects every operator
    # entity to have one and the lookup CLI's markdown renderer reads
    # `name` from here for the heading.
    cdir = paths.char_dir(kb_root, "char_002_amiya")
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "manifest.json").write_text(
        json.dumps({
            "char_id": "char_002_amiya", "name": "阿米娅",
            "appellation": "Amiya", "aliases": ["阿米娅", "Amiya"],
            "sections": [],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (cdir / "storysets.json").write_text("[]", encoding="utf-8")

    # entities.jsonl — one operator, one tier-D unknown, one shared-name pair
    entities = [
        {"id": "char_002_amiya", "name": "阿米娅", "entity_type": "operator",
         "char_id": "char_002_amiya", "appellation": "Amiya",
         "aliases": ["阿米娅", "Amiya"], "sources": ["character_table"]},
        {"id": "ent_aaaaaa", "name": "路人NPC", "entity_type": "unknown",
         "char_id": None, "appellation": None,
         "aliases": ["路人NPC"], "sources": ["kb/summaries:<关键人物>"]},
        # Ambiguity: two entities share alias `双胞胎`
        {"id": "ent_bbbbbb", "name": "双胞胎一号", "entity_type": "npc",
         "char_id": None, "appellation": None,
         "aliases": ["双胞胎一号", "双胞胎"], "sources": ["entities_curated.jsonl"]},
        {"id": "ent_cccccc", "name": "双胞胎二号", "entity_type": "npc",
         "char_id": None, "appellation": None,
         "aliases": ["双胞胎二号", "双胞胎"], "sources": ["entities_curated.jsonl"]},
    ]
    paths.entities_jsonl_path(kb_root).write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in entities) + "\n",
        encoding="utf-8",
    )

    # Minimum indexer outputs that load_kb expects.
    idx = paths.indexes_root(kb_root)
    (idx / "events_by_family.json").write_text(
        json.dumps({f: [] for f in paths.FAMILIES}), encoding="utf-8")
    for name in (
        "char_to_events_deterministic", "char_to_events_participant",
        "char_to_events_summary", "event_to_chars", "entity_to_events_summary",
    ):
        (idx / f"{name}.json").write_text("{}", encoding="utf-8")
    (idx / "stage_table.json").write_text("[]", encoding="utf-8")
    (idx / "char_table.json").write_text("[]", encoding="utf-8")
    (idx / "char_alias.json").write_text(
        json.dumps({"alias_to_char_ids": {"阿米娅": ["char_002_amiya"]}}),
        encoding="utf-8")

    return kb_root


def _run_lookup(kb_root: Path, args: list[str]) -> subprocess.CompletedProcess:
    """Run the lookup CLI as a subprocess. Returns the completed
    process so the caller can inspect returncode + stdout + stderr."""
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    return subprocess.run(
        [sys.executable, "-m", "scripts.kb.lookup", "--kb-root", str(kb_root), *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True,
    )


def test_lookup_resolved_operator_json(tmp_path: Path) -> None:
    kb_root = _build_minimal_kb(tmp_path)
    proc = _run_lookup(kb_root, ["阿米娅"])
    assert proc.returncode == 0, proc.stderr
    body = json.loads(proc.stdout)
    assert body["entity_id"] == "char_002_amiya"
    assert body["entity_type"] == "operator"


def test_lookup_resolved_by_id(tmp_path: Path) -> None:
    kb_root = _build_minimal_kb(tmp_path)
    proc = _run_lookup(kb_root, ["ent_aaaaaa"])
    assert proc.returncode == 0, proc.stderr
    body = json.loads(proc.stdout)
    assert body["entity_id"] == "ent_aaaaaa"
    assert body["entity_type"] == "unknown"


def test_lookup_markdown_render(tmp_path: Path) -> None:
    kb_root = _build_minimal_kb(tmp_path)
    proc = _run_lookup(kb_root, ["阿米娅", "--md"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("# 阿米娅")
    assert "operator" in proc.stdout


def test_lookup_ambiguous_exits_2(tmp_path: Path) -> None:
    kb_root = _build_minimal_kb(tmp_path)
    proc = _run_lookup(kb_root, ["双胞胎"])
    assert proc.returncode == 2
    assert "ambiguous" in proc.stderr
    assert "ent_bbbbbb" in proc.stderr and "ent_cccccc" in proc.stderr


def test_lookup_missing_exits_nonzero(tmp_path: Path) -> None:
    kb_root = _build_minimal_kb(tmp_path)
    proc = _run_lookup(kb_root, ["不存在XYZ"])
    assert proc.returncode != 0
    assert proc.returncode != 2  # missing is distinct from ambiguous
    assert "not found in entity registry" in proc.stderr

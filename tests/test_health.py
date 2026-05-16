"""Tests for `libs.kb.health.collect`.

Covers four interesting axes: (i) empty / partial KB, (ii) counts come
out of the three artifact trees that exist, (iii) missing vs stale —
the report distinguishes between "no manifest entry" and "manifest hash
no longer matches raw", and (iv) `check_staleness=False` skips the
hash recompute entirely (only the cheap missing-entry diff remains).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs.kb import health, paths


def _write_event_chunks(kb_root: Path, event_id: str, stages: list[tuple[str, str]]) -> dict:
    ev_dir = paths.event_dir(kb_root, event_id)
    ev_dir.mkdir(parents=True, exist_ok=True)
    stage_records = []
    for i, (name, body) in enumerate(stages):
        fname = f"stage_{i:02d}_{name}.txt"
        (ev_dir / fname).write_text(body, encoding="utf-8")
        stage_records.append({"idx": i, "name": name, "avgTag": None, "file": fname,
                              "length": len(body), "story_txt": f"activities/test/{name}"})
    manifest = {
        "event_id": event_id, "name": "evt", "entryType": "ACTIVITY",
        "source_family": "activity", "stages": stage_records,
        "total_length": sum(s["length"] for s in stage_records),
    }
    (ev_dir / "event.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest


def _write_char_chunks(kb_root: Path, char_id: str, sections: dict[str, str]) -> None:
    cdir = paths.char_dir(kb_root, char_id)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "manifest.json").write_text(
        json.dumps({"char_id": char_id, "name": char_id, "sections": list(sections)},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    for sec, body in sections.items():
        (cdir / f"{sec}.txt").write_text(body, encoding="utf-8")


def _current_event_hash(kb_root: Path, event_id: str) -> str:
    ev_dir = paths.event_dir(kb_root, event_id)
    event_json = json.loads((ev_dir / "event.json").read_text(encoding="utf-8"))
    pairs = health._read_event_stage_texts(ev_dir, event_json["stages"])
    return health._hash_pairs(pairs)


def _current_char_hash(kb_root: Path, char_id: str) -> str:
    return health._hash_pairs(health._read_char_handbook(kb_root, char_id))


# --- empty / nonexistent KB ----------------------------------------------


def test_collect_empty_kb(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    report = health.collect(kb_root, None, None)
    assert report.build["manifest_present"] is False
    assert report.counts["events"] == 0
    assert report.counts["chars"] == 0
    assert report.counts["event_summaries"] == 0
    assert report.counts["stage_summaries"] == 0
    assert report.counts["entities"] is None
    assert report.counts["relations"] is None
    assert report.staleness["events_missing_summary"] == []
    assert report.staleness["events_with_stale_summary"] == []


# --- counts -----------------------------------------------------------


def test_counts_reflect_each_tree(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    summaries_root = tmp_path / "kb_summaries"
    relations_root = tmp_path / "kb_relations"

    _write_event_chunks(kb_root, "evt_a", [("ch1", "a"), ("ch2", "b")])
    _write_event_chunks(kb_root, "evt_b", [("ch1", "c")])
    _write_char_chunks(kb_root, "char_001", {"profile": "p1", "voice": "v1"})

    paths.entities_jsonl_path(kb_root).write_text(
        '{"id":"x"}\n{"id":"y"}\n{"id":"z"}\n', encoding="utf-8"
    )
    paths.cooccurrence_jsonl_path(kb_root).write_text(
        '{"a":"x","b":"y"}\n', encoding="utf-8"
    )
    paths.relations_jsonl_path(kb_root).write_text("", encoding="utf-8")

    paths.summaries_manifest_path(summaries_root).parent.mkdir(parents=True, exist_ok=True)
    paths.summaries_manifest_path(summaries_root).write_text(
        json.dumps({
            "events": {"evt_a": {"source_hash": _current_event_hash(kb_root, "evt_a")}},
            "stages": {"evt_a/00": {}, "evt_a/01": {}},
        }),
        encoding="utf-8",
    )

    paths.relations_manifest_path(relations_root).parent.mkdir(parents=True, exist_ok=True)
    paths.relations_manifest_path(relations_root).write_text(
        json.dumps({"chars": {"char_001": {"source_hash": _current_char_hash(kb_root, "char_001")}}}),
        encoding="utf-8",
    )

    report = health.collect(kb_root, summaries_root, relations_root)
    assert report.counts["events"] == 2
    assert report.counts["chars"] == 1
    assert report.counts["event_summaries"] == 1
    assert report.counts["stage_summaries"] == 2
    assert report.counts["entities"] == 3
    assert report.counts["cooccurrence"] == 1
    assert report.counts["relations"] == 0
    assert report.counts["char_relation_files"] == 1


# --- missing vs stale ------------------------------------------------


def test_distinguishes_missing_from_stale(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    summaries_root = tmp_path / "kb_summaries"
    relations_root = tmp_path / "kb_relations"

    _write_event_chunks(kb_root, "evt_a", [("ch1", "a-original")])
    _write_event_chunks(kb_root, "evt_b", [("ch1", "b-only")])  # never summarized
    _write_char_chunks(kb_root, "char_001", {"profile": "p-original"})
    _write_char_chunks(kb_root, "char_002", {"profile": "p-only"})  # never baked

    a_hash = _current_event_hash(kb_root, "evt_a")
    c1_hash = _current_char_hash(kb_root, "char_001")

    paths.summaries_manifest_path(summaries_root).parent.mkdir(parents=True, exist_ok=True)
    paths.summaries_manifest_path(summaries_root).write_text(
        json.dumps({"events": {"evt_a": {"source_hash": a_hash}}}),
        encoding="utf-8",
    )
    paths.relations_manifest_path(relations_root).parent.mkdir(parents=True, exist_ok=True)
    paths.relations_manifest_path(relations_root).write_text(
        json.dumps({"chars": {"char_001": {"source_hash": c1_hash}}}),
        encoding="utf-8",
    )

    # Mutate raw content so evt_a / char_001 go stale.
    (paths.event_dir(kb_root, "evt_a") / "stage_00_ch1.txt").write_text(
        "a-MUTATED", encoding="utf-8"
    )
    (paths.char_dir(kb_root, "char_001") / "profile.txt").write_text(
        "p-MUTATED", encoding="utf-8"
    )

    report = health.collect(kb_root, summaries_root, relations_root)
    assert report.staleness["events_missing_summary"] == ["evt_b"]
    assert report.staleness["events_with_stale_summary"] == ["evt_a"]
    assert report.staleness["chars_missing_relations"] == ["char_002"]
    assert report.staleness["chars_with_stale_relations"] == ["char_001"]


# --- no-staleness mode skips hash recompute -------------------------


def test_no_staleness_skips_hash_recompute(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    summaries_root = tmp_path / "kb_summaries"

    _write_event_chunks(kb_root, "evt_a", [("ch1", "a")])
    paths.summaries_manifest_path(summaries_root).parent.mkdir(parents=True, exist_ok=True)
    paths.summaries_manifest_path(summaries_root).write_text(
        json.dumps({"events": {"evt_a": {"source_hash": "deliberately-wrong-hash"}}}),
        encoding="utf-8",
    )

    report = health.collect(kb_root, summaries_root, None, check_staleness=False)
    assert report.staleness["checked"] is False
    # No staleness check ran, so the wrong hash is not flagged.
    assert report.staleness["events_with_stale_summary"] == []
    # Missing-entry diff still runs (cheap, just set arithmetic).
    assert report.staleness["events_missing_summary"] == []


# --- build manifest passthrough --------------------------------------


def test_build_manifest_fields_propagate(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    paths.kb_manifest_path(kb_root).write_text(
        json.dumps({
            "build_timestamp": "2026-05-15T17:35:43Z",
            "source_data_version": "v073",
            "clean_script_hash": "abc123",
            "events_by_family": {"mainline": 2, "activity": 5},
        }),
        encoding="utf-8",
    )
    report = health.collect(kb_root, None, None)
    assert report.build["manifest_present"] is True
    assert report.build["build_timestamp"] == "2026-05-15T17:35:43Z"
    assert report.build["source_data_version"] == "v073"
    assert report.build["clean_script_hash"] == "abc123"
    assert report.by_family == {"mainline": 2, "activity": 5}


# --- error surfaces, not raises -------------------------------------


def test_unreadable_event_records_error(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    summaries_root = tmp_path / "kb_summaries"
    _write_event_chunks(kb_root, "evt_a", [("ch1", "a")])
    # Now corrupt event.json so the staleness branch raises JSONDecodeError.
    (paths.event_dir(kb_root, "evt_a") / "event.json").write_text("not json", encoding="utf-8")

    paths.summaries_manifest_path(summaries_root).parent.mkdir(parents=True, exist_ok=True)
    paths.summaries_manifest_path(summaries_root).write_text(
        json.dumps({"events": {"evt_a": {"source_hash": "irrelevant"}}}),
        encoding="utf-8",
    )

    report = health.collect(kb_root, summaries_root, None)
    assert report.staleness["events_with_stale_summary"] == []
    assert any("evt_a" in e for e in report.staleness["errors"])

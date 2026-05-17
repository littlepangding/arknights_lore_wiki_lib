"""Tests for `libs.kb.summary_qa` — the deterministic QA report.

The four passes are tested in isolation. `walk_key_chars` reads from a
tmp summaries dir; the singleton + summary-without-participant passes
take a hand-built KB-shaped stub (no game data needed). Each pass has
both a happy-path test and a regression test for the most common false
positive (an empty corpus must produce zero findings)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from libs.kb import summary_qa


# --- walk_key_chars ---------------------------------------------------


def _write_summary(root: Path, event_id: str, key_chars: list[str]) -> None:
    p = root / "events" / f"{event_id}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = (
        "<一句话概要>x</一句话概要>\n"
        "<核心剧情>x</核心剧情>\n"
        f"<关键人物>{'; '.join(key_chars)}</关键人物>\n"
        "<场景标签>x</场景标签>\n"
    )
    p.write_text(body, encoding="utf-8")


def test_walk_key_chars_collects_names_across_events(tmp_path):
    _write_summary(tmp_path, "ev_a", ["陈", "司辰"])
    _write_summary(tmp_path, "ev_b", ["陈", "罗德岛干员"])
    out = summary_qa.walk_key_chars(tmp_path)
    assert out["陈"] == ["ev_a", "ev_b"]
    assert out["司辰"] == ["ev_a"]
    assert out["罗德岛干员"] == ["ev_b"]


def test_walk_key_chars_empty_when_no_events_dir(tmp_path):
    assert summary_qa.walk_key_chars(tmp_path) == {}


# --- detect_unresolved ------------------------------------------------


def test_detect_unresolved_skips_operator_aliases():
    """A name covered by `alias_to_char_ids` is resolved (operator
    tier), even if not in the entity index — the report should not
    flag it."""
    name_events = {"陈": ["e1"], "司辰": ["e1", "e2"]}
    out = summary_qa.detect_unresolved(
        name_events,
        alias_to_char_ids={"陈": ["char_010_chen"]},
        entity_alias_to_ids={},
    )
    assert [r.name for r in out] == ["司辰"]
    assert out[0].total_events == 2


def test_detect_unresolved_skips_entity_aliases():
    """An entity alias counts as resolved too — `罗德岛` resolves
    through the curated entity index, not the operator one."""
    out = summary_qa.detect_unresolved(
        {"罗德岛": ["e1"]},
        alias_to_char_ids={},
        entity_alias_to_ids={"罗德岛": ["ent_abc123"]},
    )
    assert out == []


def test_detect_unresolved_sorts_by_frequency_desc():
    name_events = {
        "甲": ["e1"],
        "乙": ["e1", "e2", "e3"],
        "丙": ["e1", "e2"],
    }
    out = summary_qa.detect_unresolved(
        name_events,
        alias_to_char_ids={},
        entity_alias_to_ids={},
    )
    assert [r.name for r in out] == ["乙", "丙", "甲"]


def test_detect_unresolved_caps_event_ids_at_5():
    name_events = {"x": [f"e{i}" for i in range(10)]}
    out = summary_qa.detect_unresolved(
        name_events,
        alias_to_char_ids={},
        entity_alias_to_ids={},
    )
    assert len(out[0].event_ids) == 5
    assert out[0].total_events == 10


# --- detect_role_phrases ----------------------------------------------


def test_detect_role_phrases_flags_role_suffix():
    out = summary_qa.detect_role_phrases({"罗德岛干员": ["e1", "e2"]})
    assert len(out) == 1
    assert out[0].pattern == "operator_role"
    assert out[0].total_events == 2


def test_detect_role_phrases_flags_trailing_period():
    out = summary_qa.detect_role_phrases({"博士。": ["e1"]})
    assert out[0].pattern == "trailing_period"


def test_detect_role_phrases_flags_possessive_descriptor():
    out = summary_qa.detect_role_phrases({"年的父亲": ["e1"]})
    assert out[0].pattern == "possessive_descriptor"


def test_detect_role_phrases_does_not_flag_plain_names():
    """`陈`, `阿米娅`, `司辰` are plain names; none should match the
    role-phrase regexes."""
    out = summary_qa.detect_role_phrases(
        {"陈": ["e1"], "阿米娅": ["e1"], "司辰": ["e1"]}
    )
    assert out == []


# --- detect_singletons ------------------------------------------------


def _stub_kb(**overrides) -> SimpleNamespace:
    """KB-shaped attribute bag; pass only the attributes the test needs."""
    defaults = dict(
        summaries_root=None,
        entities=[],
        entity_to_events_summary={},
        char_to_events_summary={},
        char_to_events_participant={},
        char_manifests={},
        alias_to_char_ids={},
        entity_alias_to_ids={},
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_detect_singletons_keeps_only_one_event_unknowns():
    kb = _stub_kb(
        entities=[
            {"id": "ent_x", "name": "一次提及", "entity_type": "unknown"},
            {"id": "ent_y", "name": "两次提及", "entity_type": "unknown"},
            {"id": "char_002_amiya", "name": "阿米娅", "entity_type": "operator"},
        ],
        entity_to_events_summary={
            "ent_x": [{"event_id": "e1", "stage_idx": 0}],
            "ent_y": [{"event_id": "e1"}, {"event_id": "e2"}],
        },
    )
    out = summary_qa.detect_singletons(kb)
    assert [r.name for r in out] == ["一次提及"]
    assert out[0].entity_id == "ent_x"
    assert out[0].event_id == "e1"


def test_detect_singletons_ignores_operators_and_named_npcs():
    kb = _stub_kb(
        entities=[
            {"id": "char_002_amiya", "name": "阿米娅", "entity_type": "operator"},
            {"id": "ent_n", "name": "凯尔希", "entity_type": "npc"},
        ],
        entity_to_events_summary={
            "char_002_amiya": [{"event_id": "e1"}],
            "ent_n": [{"event_id": "e1"}],
        },
    )
    assert summary_qa.detect_singletons(kb) == []


# --- detect_summary_without_participant -------------------------------


def test_detect_summary_without_participant_flags_missing_participant():
    """Summary lists `陈` for `e1`; participant index has no edge for
    `(char_010_chen, e1)` → flagged."""
    kb = _stub_kb(
        char_to_events_summary={
            "char_010_chen": [
                {"event_id": "e1", "matched_aliases": ["陈"]},
                {"event_id": "e2", "matched_aliases": ["陈"]},
            ],
        },
        char_to_events_participant={
            "char_010_chen": [{"event_id": "e2"}],  # only e2 has a participant edge
        },
        char_manifests={"char_010_chen": {"name": "陈"}},
    )
    out = summary_qa.detect_summary_without_participant(kb)
    assert len(out) == 1
    assert out[0].char_id == "char_010_chen"
    assert out[0].event_id == "e1"
    assert out[0].matched_surface == "陈"


def test_detect_summary_without_participant_dedups_stage_rows_per_event():
    """Three stage-scoped summary rows for the same `(char_id, e1)`
    should produce at most one finding, not three."""
    kb = _stub_kb(
        char_to_events_summary={
            "char_x": [
                {"event_id": "e1", "stage_idx": 0, "matched_aliases": ["x"]},
                {"event_id": "e1", "stage_idx": 1, "matched_aliases": ["x"]},
                {"event_id": "e1", "stage_idx": 2, "matched_aliases": ["x"]},
            ],
        },
        char_to_events_participant={},
        char_manifests={"char_x": {"name": "x"}},
    )
    out = summary_qa.detect_summary_without_participant(kb)
    assert len(out) == 1


def test_detect_summary_without_participant_zero_when_indexes_align():
    kb = _stub_kb(
        char_to_events_summary={
            "char_x": [{"event_id": "e1", "matched_aliases": ["x"]}],
        },
        char_to_events_participant={
            "char_x": [{"event_id": "e1"}],
        },
        char_manifests={"char_x": {"name": "x"}},
    )
    assert summary_qa.detect_summary_without_participant(kb) == []


# --- build_qa_report (driver) -----------------------------------------


def test_build_qa_report_runs_all_passes(tmp_path):
    _write_summary(tmp_path, "ev_a", ["陈", "罗德岛干员", "未知人甲"])
    kb = _stub_kb(
        summaries_root=tmp_path,
        alias_to_char_ids={"陈": ["char_010_chen"]},
        entity_alias_to_ids={},
        entities=[
            {"id": "ent_x", "name": "孤儿", "entity_type": "unknown"},
        ],
        entity_to_events_summary={"ent_x": [{"event_id": "e1"}]},
        char_to_events_summary={
            "char_010_chen": [{"event_id": "ev_a", "matched_aliases": ["陈"]}],
        },
        char_to_events_participant={"char_010_chen": []},
        char_manifests={"char_010_chen": {"name": "陈"}},
    )
    report = summary_qa.build_qa_report(kb)
    assert {r.name for r in report.unresolved} == {"罗德岛干员", "未知人甲"}
    assert {r.name for r in report.singletons} == {"孤儿"}
    assert {r.name for r in report.role_phrases} == {"罗德岛干员"}
    assert [r.event_id for r in report.summary_without_participant] == ["ev_a"]
    assert report.total_findings() == 5  # 2 + 1 + 1 + 1


def test_build_qa_report_clean_kb_yields_zero_findings(tmp_path):
    """A KB with no summaries and no entities should report nothing —
    the report renderer prints a 'clean' marker in that case."""
    kb = _stub_kb()
    report = summary_qa.build_qa_report(kb)
    assert report.total_findings() == 0


# --- render_report ----------------------------------------------------


def test_render_report_omits_empty_sections():
    report = summary_qa.QAReport(
        unresolved=[summary_qa.UnresolvedName("司辰", ["e1"], 1)],
    )
    md = summary_qa.render_report(report)
    # The detail section for unresolved is rendered…
    assert "## Unresolved" in md
    assert "司辰" in md
    # …but empty buckets get no `## …` section (the header summary still
    # lists their zero counts, by design).
    assert "## Tier-D singletons" not in md
    assert "## Role-phrase" not in md


def test_render_report_marks_clean_kb():
    md = summary_qa.render_report(summary_qa.QAReport())
    assert "no findings" in md

"""Tests for `libs.kb.relations_validate` — post-bake substring quote
validator. The validator catches the failure mode the IS-mode reserve-
operator audit surfaced: schema-grounded but content-fabricated rows
where the LLM cites sections that don't exist with quotes it invented."""

from __future__ import annotations

import json
from pathlib import Path

from libs.kb import relations_validate
from libs.kb.relations_validate import (
    QuoteMiss,
    _split_on_ellipsis,
    validate_all,
    validate_char,
)


def _make_kb(tmp_path: Path, char_id: str, sections: dict[str, str]) -> Path:
    cdir = tmp_path / "kb" / "chars" / char_id
    cdir.mkdir(parents=True)
    (cdir / "manifest.json").write_text(
        json.dumps({"char_id": char_id, "name": "测试"}), encoding="utf-8"
    )
    for name, body in sections.items():
        (cdir / name).write_text(body, encoding="utf-8")
    return tmp_path / "kb"


def test_split_on_ellipsis_no_marker():
    chunks, had = _split_on_ellipsis("abc")
    assert chunks == ["abc"]
    assert had is False


def test_split_on_ellipsis_chinese_double():
    chunks, had = _split_on_ellipsis("前段……后段")
    assert chunks == ["前段", "后段"]
    assert had is True


def test_split_on_ellipsis_ascii_dots():
    chunks, had = _split_on_ellipsis("aaa...bbb")
    assert chunks == ["aaa", "bbb"]
    assert had is True


def test_split_on_ellipsis_drops_empty_chunks():
    chunks, had = _split_on_ellipsis("……前段……")
    assert chunks == ["前段"]
    assert had is True


def test_split_on_ellipsis_treats_mixed_run_as_one():
    chunks, had = _split_on_ellipsis("aaa…...bbb")
    assert chunks == ["aaa", "bbb"]
    assert had is True


def test_validate_char_passes_verbatim_quote(tmp_path):
    kb_root = _make_kb(
        tmp_path,
        "char_x",
        {"archive.txt": "客观履历:\n陈是龙门高级警司。"},
    )
    rows = [
        {
            "head": "char_x",
            "type": "occupation_of",
            "tail_name": "龙门",
            "source_section": "客观履历",
            "quote": "陈是龙门高级警司。",
        }
    ]
    misses, grounded = validate_char(kb_root, "char_x", rows)
    assert grounded == 1
    assert misses == []


def test_validate_char_passes_ellipsis_truncated_quote(tmp_path):
    """A quote ending in `……` is accepted when the prefix is in the
    handbook — that's the LLM truncating, not fabricating."""
    kb_root = _make_kb(
        tmp_path,
        "char_x",
        {"archive.txt": "客观履历:\n陈是龙门高级警司，性格刚烈。"},
    )
    rows = [
        {
            "type": "occupation_of",
            "tail_name": "龙门",
            "source_section": "客观履历",
            "quote": "陈是龙门高级警司……",
        }
    ]
    misses, _ = validate_char(kb_root, "char_x", rows)
    assert misses == []


def test_validate_char_passes_internal_ellipsis_when_both_sides_match(tmp_path):
    kb_root = _make_kb(
        tmp_path,
        "char_x",
        {"voice.txt": "我会保护你的，无论发生什么事情。"},
    )
    rows = [
        {
            "type": "ally_of",
            "tail_name": "博士",
            "source_section": "语音",
            "quote": "我会保护你的……无论发生什么事情",
        }
    ]
    misses, _ = validate_char(kb_root, "char_x", rows)
    assert misses == []


def test_validate_char_flags_fabricated_quote_on_empty_handbook(tmp_path):
    """The reserve-operator failure mode: empty handbook + LLM
    inventing a 罗德岛预备干员 stub citing a non-existent section."""
    kb_root = _make_kb(tmp_path, "char_x", {})
    rows = [
        {
            "type": "member_of",
            "tail_name": "罗德岛",
            "source_section": "客观履历",
            "quote": "罗德岛预备干员，负责后勤支援工作。",
        }
    ]
    misses, _ = validate_char(kb_root, "char_x", rows)
    assert len(misses) == 1
    miss = misses[0]
    assert miss.handbook_empty is True
    assert miss.had_ellipsis is False
    assert miss.chunks_unmatched == ["罗德岛预备干员，负责后勤支援工作。"]


def test_validate_char_flags_quote_with_no_overlap(tmp_path):
    """Quote text simply doesn't appear in the (non-empty) handbook."""
    kb_root = _make_kb(
        tmp_path,
        "char_x",
        {"archive.txt": "客观履历:\n陈在龙门近卫局工作。"},
    )
    rows = [
        {
            "type": "ally_of",
            "tail_name": "霜叶",
            "source_section": "语音",
            "quote": "我和霜叶一起执行过任务。",
        }
    ]
    misses, _ = validate_char(kb_root, "char_x", rows)
    assert len(misses) == 1
    assert misses[0].handbook_empty is False
    assert misses[0].chunks_unmatched == ["我和霜叶一起执行过任务。"]


def test_validate_char_flags_partial_ellipsis_match(tmp_path):
    """A quote like `<real>……<invented>` should be flagged because
    one chunk has no overlap with the handbook."""
    kb_root = _make_kb(
        tmp_path,
        "char_x",
        {"voice.txt": "我会保护你的。"},
    )
    rows = [
        {
            "type": "ally_of",
            "tail_name": "霜叶",
            "source_section": "语音",
            "quote": "我会保护你的……和霜叶一起",
        }
    ]
    misses, _ = validate_char(kb_root, "char_x", rows)
    assert len(misses) == 1
    miss = misses[0]
    assert miss.had_ellipsis is True
    assert miss.chunks_total == 2
    assert miss.chunks_unmatched == ["和霜叶一起"]


def test_validate_char_ignores_rows_without_quote(tmp_path):
    kb_root = _make_kb(tmp_path, "char_x", {"archive.txt": "anything"})
    rows = [
        {"type": "member_of", "tail_name": "罗德岛"},  # no quote field
        {"type": "ally_of", "tail_name": "X", "quote": ""},  # empty quote
        {"type": "ally_of", "tail_name": "Y", "quote": None},  # null quote
    ]
    misses, grounded = validate_char(kb_root, "char_x", rows)
    assert grounded == 0
    assert misses == []


def test_validate_all_aggregates_across_chars(tmp_path, monkeypatch):
    kb_root = _make_kb(
        tmp_path,
        "char_a",
        {"archive.txt": "陈是龙门高级警司。"},
    )
    _make_kb(
        tmp_path,
        "char_b",
        {"archive.txt": "霜叶在伦蒂尼姆服役。"},
    )
    rel_root = tmp_path / "kb" / "relations"
    chars_dir = rel_root / "chars"
    chars_dir.mkdir(parents=True)
    (chars_dir / "char_a.jsonl").write_text(
        json.dumps(
            {
                "type": "occupation_of",
                "tail_name": "龙门",
                "source_section": "客观履历",
                "quote": "陈是龙门高级警司。",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (chars_dir / "char_b.jsonl").write_text(
        json.dumps(
            {
                "type": "ally_of",
                "tail_name": "假人",
                "source_section": "语音",
                "quote": "我和假人一起战斗过。",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # `validate_all` uses `read_char_handbook` (which reads from kb_root
    # / "chars" / <cid>) for content lookup. The fixture wires that up;
    # just point relations_root at the per-char JSONL dir.
    report = validate_all(kb_root, rel_root)
    assert report.chars_checked == 2
    assert report.rows_grounded == 2
    assert len(report.misses) == 1
    assert report.misses[0].char_id == "char_b"
    assert report.misses[0].chunks_unmatched == ["我和假人一起战斗过。"]


def test_quote_miss_carries_diagnostics_for_split_quotes(tmp_path):
    kb_root = _make_kb(
        tmp_path,
        "char_x",
        {"voice.txt": "前段内容。"},
    )
    rows = [
        {
            "type": "ally_of",
            "tail_name": "X",
            "source_section": "语音",
            "quote": "前段内容……中段不存在……后段也没有",
        }
    ]
    misses, _ = validate_char(kb_root, "char_x", rows)
    miss = misses[0]
    assert miss.had_ellipsis is True
    assert miss.chunks_total == 3
    assert sorted(miss.chunks_unmatched) == ["中段不存在", "后段也没有"]

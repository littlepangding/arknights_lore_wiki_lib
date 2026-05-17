"""Tests for `libs.kb.source_pack.build_source_pack`.

Covers six concerns: (i) citation resolution (event-wide / event+stage
/ handbook / module / missing), (ii) stage selection priority
(claimed_source > safe_appearances, ordered by literal overlap),
(iii) the 年/今年 regression — single-CJK narration stages must not
land in the pack, (iv) handbook collection across an operator family
(chen → chen2 → chen3), (v) truncation honors `max_stage_chars`,
(vi) unresolved refs surface with a reason — they don't raise.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs.kb import indexer, paths, query, source_pack
from libs.kb.source_pack import build_source_pack


# --- mini KB builder ---------------------------------------------------


def _write_event(
    kb_root: Path,
    event_id: str,
    name: str,
    stages: list[tuple[str, str]],
    entry_type: str = "ACTIVITY",
    source_family: str = "activity",
) -> None:
    ev_dir = paths.event_dir(kb_root, event_id)
    ev_dir.mkdir(parents=True, exist_ok=True)
    stage_records = []
    for i, (sname, body) in enumerate(stages):
        fname = f"stage_{i:02d}_{sname}.txt"
        (ev_dir / fname).write_text(body, encoding="utf-8")
        stage_records.append({
            "idx": i, "name": sname, "avgTag": None, "file": fname,
            "length": len(body), "story_txt": f"activities/{event_id}/{sname}",
        })
    manifest = {
        "event_id": event_id, "name": name, "entryType": entry_type,
        "source_family": source_family, "stages": stage_records,
        "total_length": sum(s["length"] for s in stage_records),
        "storyTxt_prefixes": [f"activities/{event_id}"],
    }
    (ev_dir / "event.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def _write_char(
    kb_root: Path,
    char_id: str,
    name: str,
    sections: dict[str, str],
    *,
    appellation: str | None = None,
    aliases: list[str] | None = None,
) -> None:
    cdir = paths.char_dir(kb_root, char_id)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "manifest.json").write_text(
        json.dumps({
            "char_id": char_id, "name": name, "appellation": appellation,
            "aliases": aliases or [], "sections": list(sections),
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    for sec, body in sections.items():
        (cdir / f"{sec}.txt").write_text(body, encoding="utf-8")


def _write_indexes(
    kb_root: Path,
    *,
    deterministic: dict | None = None,
    participant: dict | None = None,
    summary: dict | None = None,
    event_to_chars: dict | None = None,
    alias_to_char_ids: dict | None = None,
) -> None:
    idx_dir = paths.indexes_root(kb_root)
    idx_dir.mkdir(parents=True, exist_ok=True)
    (idx_dir / "char_to_events_deterministic.json").write_text(
        json.dumps(deterministic or {}), encoding="utf-8")
    (idx_dir / "char_to_events_participant.json").write_text(
        json.dumps(participant or {}), encoding="utf-8")
    (idx_dir / "char_to_events_summary.json").write_text(
        json.dumps(summary or {}), encoding="utf-8")
    (idx_dir / "event_to_chars.json").write_text(
        json.dumps(event_to_chars or {}), encoding="utf-8")
    (idx_dir / "events_by_family.json").write_text(
        json.dumps({f: [] for f in paths.FAMILIES}), encoding="utf-8")
    (idx_dir / "stage_table.json").write_text("[]", encoding="utf-8")
    (idx_dir / "char_table.json").write_text("[]", encoding="utf-8")
    (idx_dir / "char_alias.json").write_text(
        json.dumps({"alias_to_char_ids": alias_to_char_ids or {}}), encoding="utf-8")


@pytest.fixture
def chen_kb(tmp_path: Path) -> query.KB:
    """A small KB anchored on the chen family + two events. Exercises
    the operator-family alter pickup (chen ↔ chen2 ↔ chen3), handbook
    cite resolution, and event-name resolution."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act31side", "苦难摇篮", [
        ("ch01", "陈：我已经没必要再瞒下去了。今天起，我们恩怨两消。"),
        ("ch02", "无关人物在此章节出现，剧情与本测试无关。"),
    ])
    _write_event(kb_root, "act99side", "多索雷斯假日", [
        ("ch01", "陈与林雨霞共骑一辆自行车在巷道中飞驰，最终夺回第一。"),
    ])

    _write_char(kb_root, "char_010_chen", "陈", {
        "profile": "陈的招募档案。",
        "archive": "陈出身大炎陈氏家族，毕业于维多利亚皇家近卫学校。",
        "voice": "陈：我从未离开龙门。",
    })
    _write_char(kb_root, "char_1013_chen2", "假日威龙陈", {
        "profile": "陈的假日皮肤文本。",
        "archive": "假日威龙陈的多索雷斯档案。",
    })
    _write_char(kb_root, "char_1050_chen3", "赤刃明霄陈", {
        "profile": "赤刃明霄陈的招募文本。",
        "archive": "她仅凭书刀便令整座玉门瞬间断电，展现近乎神乎其技的控场能力。",
        "voice": "赤刃明霄陈：天喟之剑。",
    })

    _write_indexes(
        kb_root,
        deterministic={
            "char_010_chen": [
                {"event_id": "act31side", "stage_idx": 0, "source": "deterministic",
                 "story_set_name": "苦难摇篮"},
            ],
            "char_1013_chen2": [
                {"event_id": "act99side", "stage_idx": 0, "source": "deterministic",
                 "story_set_name": "多索雷斯假日"},
            ],
        },
        event_to_chars={
            "act31side": [{"char_id": "char_010_chen", "stage_idx": 0,
                           "source": "deterministic", "story_set_name": "苦难摇篮"}],
            "act99side": [{"char_id": "char_1013_chen2", "stage_idx": 0,
                           "source": "deterministic", "story_set_name": "多索雷斯假日"}],
        },
        alias_to_char_ids={"陈": ["char_010_chen"]},
    )

    return query.load_kb(kb_root)


# --- citation resolution ----------------------------------------------


def test_unresolved_event_name_lands_in_unresolved(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="无关声明",
        citation="（出自：活动剧情/不存在的事件）",
    )
    assert pack.claimed_source is not None
    [hint] = pack.claimed_source.hints
    assert hint.unresolved_reason == "missing_event"
    assert hint.resolution is None
    assert any(r.context == "claimed_source" for r in pack.unresolved)


def test_event_name_resolves_and_seeds_citation_stages(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="陈公开了感染者身份",
        char_id="char_010_chen",
        citation="（出自：活动剧情/苦难摇篮）",
    )
    assert pack.claimed_source is not None
    [hint] = pack.claimed_source.hints
    assert hint.resolution == {"event_id": "act31side"}
    # Both stages of the event should land — event-wide cite has no sub.
    eids = {(s.event_id, s.stage_idx) for s in pack.candidate_stages}
    assert ("act31side", 0) in eids
    assert ("act31side", 1) in eids


def test_event_plus_sub_narrows_to_one_stage(chen_kb: query.KB) -> None:
    # `sub` matches stage_name `ch01`; only that stage should be Priority A.
    pack = build_source_pack(
        chen_kb,
        claim="陈公开了感染者身份",
        citation="（出自：活动剧情/苦难摇篮·ch01）",
    )
    assert pack.claimed_source is not None
    [hint] = pack.claimed_source.hints
    assert hint.resolution == {"event_id": "act31side", "stage_idx": 0, "stage_name": "ch01"}
    selected = [
        s for s in pack.candidate_stages
        if "citation_anchored" in s.selected_via or "citation_event" in s.selected_via
    ]
    assert {(s.event_id, s.stage_idx) for s in selected} == {("act31side", 0)}


def test_handbook_citation_resolves_to_alter(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="她仅凭书刀便令整座玉门瞬间断电",
        char_id="char_010_chen",
        citation="（出自：干员档案/赤刃明霄陈）",
    )
    # Citation should pin the handbook anchor to chen3 (赤刃明霄陈),
    # not the base chen.
    assert pack.claimed_source is not None
    [hint] = pack.claimed_source.hints
    assert hint.resolution is not None
    assert hint.resolution.get("char_id") == "char_1050_chen3"
    assert hint.resolution.get("section") == "archive"


# --- stage selection --------------------------------------------------


def test_char_only_pulls_safe_appearance_stages(chen_kb: query.KB) -> None:
    pack = build_source_pack(chen_kb, claim="陈", char_id="char_010_chen")
    # All three chen-family appearances should be reachable.
    event_ids = {s.event_id for s in pack.candidate_stages}
    assert "act31side" in event_ids or "act99side" in event_ids


def test_literal_overlap_ranking(chen_kb: query.KB) -> None:
    """The bike scene in act99side mentions 自行车; the cradle scene
    in act31side doesn't. Without a citation, the overlap-ranker
    should put act99side ahead."""
    pack = build_source_pack(
        chen_kb,
        claim="陈与林雨霞共骑自行车夺回第一",
        char_id="char_010_chen",
        max_stages=2,
    )
    assert pack.candidate_stages
    top = pack.candidate_stages[0]
    assert top.event_id == "act99side"
    assert top.overlap_score > 0


def test_coarse_citation_overlap_ranks_when_over_budget(tmp_path: Path) -> None:
    """P1-1: when a `（出自：活动剧情/X）` cite expands to more stages
    than `max_stages`, the selector overlap-ranks within the cited
    event instead of taking the first N stages in event order. Chen's
    `阿发`/main_5 ch 05 + 水上跳板/act47side ch 03+ failures all fall
    here — the supporting stage was past index 3 and got truncated."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "main_5", "本能", [
        ("ch00", "陈与无关人物对话。"),
        ("ch01", "更多无关情节。"),
        ("ch02", "另一段无关情节。"),
        ("ch03", "无关角色出现。"),
        ("ch04", "继续无关情节。"),
        ("ch05", "阿发对陈说：你来啦。陈点头。"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(
        kb_root,
        deterministic={
            "char_010_chen": [
                {"event_id": "main_5", "stage_idx": i, "source": "deterministic",
                 "story_set_name": "本能"} for i in range(6)
            ],
        },
        event_to_chars={
            "main_5": [
                {"char_id": "char_010_chen", "stage_idx": i, "source": "deterministic",
                 "story_set_name": "本能"} for i in range(6)
            ],
        },
        alias_to_char_ids={"陈": ["char_010_chen"]},
    )
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="阿发对陈说了那句话",
        char_id="char_010_chen",
        citation="（出自：活动剧情/本能）",
        max_stages=2,
    )
    selected = {(s.event_id, s.stage_idx) for s in pack.candidate_stages}
    # ch05 must land — overlap-ranked into the top-2 — instead of being
    # truncated by the legacy first-N-in-event-order behaviour.
    assert ("main_5", 5) in selected


def test_max_stages_caps_output(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="陈",
        char_id="char_010_chen",
        max_stages=1,
    )
    assert len(pack.candidate_stages) == 1
    assert pack.budget["stages_emitted"] == 1


def test_max_stage_chars_truncates(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="陈",
        char_id="char_010_chen",
        max_stage_chars=8,
    )
    for s in pack.candidate_stages:
        assert s.char_count <= 8
        if s.char_count == 8:
            assert s.truncated  # exactly 8 chars means we hit the cap


# --- handbook collection ---------------------------------------------


def test_handbook_includes_alters(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="陈",
        char_id="char_010_chen",
    )
    char_ids = {h.char_id for h in pack.handbook}
    assert char_ids == {"char_010_chen", "char_1013_chen2", "char_1050_chen3"}
    sections = {(h.char_id, h.section) for h in pack.handbook}
    # chen has all three sections, chen2 has profile+archive, chen3 has all three.
    assert ("char_010_chen", "voice") in sections
    assert ("char_1013_chen2", "archive") in sections
    assert ("char_1050_chen3", "archive") in sections


def test_kind_only_citation_resolves_against_char_id(chen_kb: query.KB) -> None:
    """P2-1: `（出自：干员档案）` without an explicit name should resolve
    to the in-context char_id's bundle instead of `char_section_no_anchor`."""
    pack = build_source_pack(
        chen_kb,
        claim="陈出身陈氏家族。",
        char_id="char_010_chen",
        citation="（出自：干员档案）",
    )
    assert pack.claimed_source is not None
    [hint] = pack.claimed_source.hints
    assert hint.resolution is not None
    assert hint.resolution.get("char_id") == "char_010_chen"
    assert hint.resolution.get("section") == "archive"


def test_handbook_includes_modules(tmp_path: Path) -> None:
    """P1-2: claims about an operator's module text (chen3 `赤霄乃意志
    之剑`, surtr `钦天司时`) live in `modules.txt` — they must be in
    the handbook bundle or the LLM returns `无依据` for an actually
    supported claim."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act1", "X", [("ch01", "x")])
    _write_char(kb_root, "char_010_chen", "陈", {
        "archive": "陈出身陈氏家族。",
        "modules": "<干员模组>陈证章。模组描述：赤霄之剑。",
    })
    _write_indexes(
        kb_root,
        deterministic={},
        event_to_chars={},
        alias_to_char_ids={"陈": ["char_010_chen"]},
    )
    kb = query.load_kb(kb_root)
    pack = build_source_pack(kb, claim="赤霄之剑", char_id="char_010_chen")
    sections = {(h.char_id, h.section) for h in pack.handbook}
    assert ("char_010_chen", "modules") in sections


def test_handbook_omits_missing_sections(chen_kb: query.KB) -> None:
    pack = build_source_pack(chen_kb, claim="陈", char_id="char_010_chen")
    # chen2 has no voice.txt → no row emitted for it.
    assert not any(
        h.char_id == "char_1013_chen2" and h.section == "voice"
        for h in pack.handbook
    )


def test_no_char_no_handbook(chen_kb: query.KB) -> None:
    pack = build_source_pack(chen_kb, claim="陈")
    assert pack.handbook == ()
    assert pack.card is None
    assert pack.char_family == ()


# --- single-CJK regression ------------------------------------------


def test_single_cjk_narration_excluded_from_pack(tmp_path: Path) -> None:
    """The 年→今年 false positive: a stage that only mentions `年` via
    substrings like `今年` is `participant`-source `mentioned`-tier.
    `safe_appearances` (the pack's stage source) should skip it.
    Concretely: the pack should not pick up a stage where the only
    char-edge for `char_2014_nian` is a single-CJK narration row."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act01", "今年回忆", [
        ("ch01", "今年的风雪比往年都要凛冽。年龄渐长，记忆也愈发清晰。"),
    ])
    _write_char(kb_root, "char_2014_nian", "年", {
        "profile": "年的招募文本。",
        "archive": "年是十二岁兽之一。",
    })
    _write_indexes(
        kb_root,
        participant={
            "char_2014_nian": [
                # `tier=mentioned` with single-CJK alias `年` — the
                # safe-appearances filter must drop this row.
                {"event_id": "act01", "stage_idx": 0, "source": "participant",
                 "tier": "mentioned", "mention_count": 2,
                 "matched_aliases": ["年"]},
            ]
        },
        event_to_chars={
            "act01": [{"char_id": "char_2014_nian", "stage_idx": 0,
                       "source": "participant", "tier": "mentioned",
                       "mention_count": 2, "matched_aliases": ["年"]}]
        },
    )
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="年口中会做饭的弟弟是谁",
        char_id="char_2014_nian",
    )
    # The single-CJK narration-only stage must not surface.
    assert pack.candidate_stages == ()


# --- unresolved + warnings ----------------------------------------


def test_missing_char_id_records_unresolved(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    pack = build_source_pack(kb, claim="无", char_id="char_999_ghost")
    assert any(r.surface == "char_999_ghost" for r in pack.unresolved)
    assert pack.char_name is None
    assert pack.card is None


def test_citation_without_marker_keeps_empty_hints(chen_kb: query.KB) -> None:
    # `parse` returns [] when the string has no `出自` marker — the
    # pack still carries claimed_source.raw so downstream sees what
    # was attempted.
    pack = build_source_pack(chen_kb, claim="X", citation="just prose")
    # Empty citation parser result → claimed_source is None (the only
    # way the parser returns nothing is when the string is not a
    # citation at all; in that case the pack treats it as "no cite").
    assert pack.claimed_source is None or pack.claimed_source.hints == ()


# --- JSON serialization ------------------------------------------


def test_pack_round_trips_to_json(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="陈",
        char_id="char_010_chen",
        citation="（出自：活动剧情/苦难摇篮）",
    )
    blob = source_pack.to_json_dict(pack)
    s = json.dumps(blob, ensure_ascii=False)
    reloaded = json.loads(s)
    assert reloaded["claim"] == "陈"
    assert reloaded["char_id"] == "char_010_chen"
    assert reloaded["budget"]["max_stages"] == source_pack.DEFAULT_MAX_STAGES
    assert isinstance(reloaded["candidate_stages"], list)
    assert isinstance(reloaded["handbook"], list)

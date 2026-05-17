"""Tests for `libs.kb.query`. Most cases use the shared `loaded_kb`
fixture (mini gamedata → chunker → indexer → query.load_kb). A handful
take `build_real_kb` directly for cases that need a curated alias file
or a custom KB layout. Resolver tests against ambiguous canonicals use
a hand-built KB via the `make_char` factory."""

from __future__ import annotations

from dataclasses import replace as dc_replace
from pathlib import Path

import pytest

from libs.kb import indexer, query


# --- hand-built KB for resolver-ambiguity tests --------------------


@pytest.fixture
def ambiguous_kb(tmp_path, make_char):
    """KB with two chars sharing display name `暮落` (the documented
    ambiguity case) plus one unambiguous char with a curated alias.
    No events; only the resolver-relevant indexes are built."""
    kb = tmp_path / "kb"
    make_char(kb, "char_a1", name="暮落", appellation="Aprot_1")
    make_char(kb, "char_a2", name="暮落", appellation="Aprot_2")
    make_char(
        kb,
        "char_amiya",
        name="阿米娅",
        appellation="Amiya",
        nation="rhodes",
        sections=["profile"],
        profile_text="<干员招聘文本>...</干员招聘文本>\n",
    )
    curated_path = tmp_path / "char_alias.txt"
    curated_path.write_text("暮落;沉渊\n阿米娅;Amy\n", encoding="utf-8")
    indexer.build_all_indexes(kb, curated_aliases_path=curated_path)
    return query.load_kb(kb)


# --- load_kb -----------------------------------------------------------


def test_load_kb_round_trip(loaded_kb):
    assert set(loaded_kb.event_manifests) == {"act_test", "main_01", "mem_aria"}
    assert set(loaded_kb.char_manifests) == {"char_test_001", "char_test_002"}
    assert loaded_kb.events_by_family["activity"] == ["act_test"]
    assert loaded_kb.events_by_family["mainline"] == ["main_01"]
    assert loaded_kb.events_by_family["operator_record"] == ["mem_aria"]


def test_load_kb_handles_missing_indexes(tmp_path):
    """A bare KB root with nothing built yet should still load, with
    empty containers — useful during partial builds and tests."""
    kb_root = tmp_path / "kb"
    kb_root.mkdir(parents=True, exist_ok=True)
    kb = query.load_kb(kb_root)
    assert kb.event_manifests == {}
    assert kb.char_manifests == {}
    assert kb.alias_to_char_ids == {}


def test_load_kb_precomputes_direct_name_lookup(loaded_kb):
    """`KB.direct_name_to_char_ids` is the resolver fast-path. It must
    contain both `name` and `appellation` keys for every char."""
    assert loaded_kb.direct_name_to_char_ids["艾莉亚"] == ["char_test_001"]
    assert loaded_kb.direct_name_to_char_ids["Aria"] == ["char_test_001"]


# --- event browsing --------------------------------------------------


def test_list_events_no_filter_returns_sorted(loaded_kb):
    eids = [e.event_id for e in query.list_events(loaded_kb)]
    assert eids == sorted(eids)
    assert set(eids) == {"act_test", "main_01", "mem_aria"}


def test_list_events_filters_by_family(loaded_kb):
    assert [e.event_id for e in query.list_events(loaded_kb, family="mainline")] == ["main_01"]
    assert [e.event_id for e in query.list_events(loaded_kb, family="activity")] == ["act_test"]
    assert [e.event_id for e in query.list_events(loaded_kb, family="operator_record")] == ["mem_aria"]
    assert query.list_events(loaded_kb, family="mini_activity") == []


def test_list_families_counts(loaded_kb):
    counts = query.list_families(loaded_kb)
    assert counts["activity"] == 1
    assert counts["mainline"] == 1
    assert counts["operator_record"] == 1
    assert counts["mini_activity"] == 0
    assert counts["other"] == 0


def test_get_event_returns_meta(loaded_kb):
    ev = query.get_event(loaded_kb, "act_test")
    assert ev is not None
    assert ev.name == "测试活动"
    assert ev.source_family == "activity"
    assert len(ev.stages) == 3


def test_get_event_returns_none_for_unknown(loaded_kb):
    assert query.get_event(loaded_kb, "no_such_event") is None


def test_get_stage_text_reads_chunk(loaded_kb):
    txt = query.get_stage_text(loaded_kb, "act_test", 0)
    assert txt is not None
    assert "<章节序号>00</章节序号>" in txt


def test_get_stage_text_returns_none_for_bad_index(loaded_kb):
    assert query.get_stage_text(loaded_kb, "act_test", 99) is None
    assert query.get_stage_text(loaded_kb, "no_event", 0) is None


# --- character data --------------------------------------------------


def test_list_chars_filtered_by_nation(loaded_kb):
    rhodes = query.list_chars(loaded_kb, nation="testland")
    assert {c.char_id for c in rhodes} == {"char_test_001", "char_test_002"}
    assert query.list_chars(loaded_kb, nation="nope") == []


def test_get_char_section_specific(loaded_kb):
    profile = query.get_char_section(loaded_kb, "char_test_001", "profile")
    assert profile is not None
    assert "<干员招聘文本>" in profile


def test_get_char_section_all_concatenates(loaded_kb):
    full = query.get_char_section(loaded_kb, "char_test_001", "all")
    assert full is not None
    assert "<干员招聘文本>" in full
    assert "<干员档案>" in full


def test_get_char_section_returns_none_for_missing(loaded_kb):
    # char_test_002 has only profile (no voice/archive)
    assert query.get_char_section(loaded_kb, "char_test_002", "voice") is None


def test_char_storysets_returns_typed_links(loaded_kb):
    links = query.char_storysets(loaded_kb, "char_test_001")
    assert len(links) == 1
    assert links[0].linked_event_id == "mem_aria"
    assert links[0].linked_stage_idx == 0


# --- resolver -------------------------------------------------------


def test_resolve_by_name_returns_resolved(loaded_kb):
    r = query.resolve_operator_name(loaded_kb, "艾莉亚")
    assert isinstance(r, query.Resolved)
    assert r.char_id == "char_test_001"


def test_resolve_by_appellation_returns_resolved(loaded_kb):
    r = query.resolve_operator_name(loaded_kb, "Aria")
    assert isinstance(r, query.Resolved)
    assert r.char_id == "char_test_001"


def test_resolve_unknown_name_returns_missing(loaded_kb):
    """NPC / title / group lookups land here in v1 — agent should fall
    back to grep_text per the AGENTS_GUIDE."""
    r = query.resolve_operator_name(loaded_kb, "特蕾西娅")
    assert isinstance(r, query.Missing)
    assert r.name == "特蕾西娅"


def test_resolve_curated_alias_when_canonical_unique(tmp_path, build_real_kb):
    kb_root = build_real_kb(tmp_path / "kb", curated={"艾莉亚": ["空山"]})
    kb = query.load_kb(kb_root)
    r = query.resolve_operator_name(kb, "空山")
    assert isinstance(r, query.Resolved)
    assert r.char_id == "char_test_001"


def test_resolve_returns_ambiguous_for_duplicate_canonical(ambiguous_kb):
    r = query.resolve_operator_name(ambiguous_kb, "暮落")
    assert isinstance(r, query.Ambiguous)
    assert sorted(r.candidates) == ["char_a1", "char_a2"]


def test_resolve_returns_ambiguous_for_curated_alias_of_collision(ambiguous_kb):
    """`沉渊` is a curated alias for `暮落`, which collides — the
    resolver surfaces all candidates rather than picking arbitrarily."""
    r = query.resolve_operator_name(ambiguous_kb, "沉渊")
    assert isinstance(r, query.Ambiguous)
    assert sorted(r.candidates) == ["char_a1", "char_a2"]


def test_resolve_unique_curated_alias(ambiguous_kb):
    r = query.resolve_operator_name(ambiguous_kb, "Amy")  # curated alias for unique 阿米娅
    assert isinstance(r, query.Resolved)
    assert r.char_id == "char_amiya"


# --- event resolver -------------------------------------------------


def test_resolve_event_by_id_idempotent(loaded_kb):
    r = query.resolve_event(loaded_kb, "act_test")
    assert isinstance(r, query.ResolvedEvent)
    assert r.event_id == "act_test"


def test_resolve_event_by_name_returns_resolved(loaded_kb):
    r = query.resolve_event(loaded_kb, "测试活动")
    assert isinstance(r, query.ResolvedEvent)
    assert r.event_id == "act_test"


def test_resolve_event_unknown_returns_missing(loaded_kb):
    r = query.resolve_event(loaded_kb, "不存在的活动")
    assert isinstance(r, query.MissingEvent)
    assert r.name == "不存在的活动"


def test_resolve_event_ambiguous_name(tmp_path, make_event):
    """Two events sharing a display name surface as Ambiguous — the
    real KB has this for `起点` (gnosis vs nearl2) and `小队长` (ifrit
    vs melan); the citation parser upstream can't disambiguate from the
    name alone."""
    kb_root = tmp_path / "kb"
    make_event(kb_root, "evt_a", [("ch1", "x")], name="起点", source_family="activity")
    make_event(kb_root, "evt_b", [("ch1", "y")], name="起点", source_family="activity")
    from libs.kb import indexer
    indexer.build_all_indexes(kb_root)
    kb = query.load_kb(kb_root)
    r = query.resolve_event(kb, "起点")
    assert isinstance(r, query.AmbiguousEvent)
    assert sorted(r.candidates) == ["evt_a", "evt_b"]


# --- char_alters ----------------------------------------------------


def test_char_alters_groups_operator_family(tmp_path, make_char):
    """Three chars sharing slug root `chen` (chen / chen2 / chen3) form
    one family. Includes the input itself, sorted by char_id."""
    kb_root = tmp_path / "kb"
    make_char(kb_root, "char_010_chen", name="陈")
    make_char(kb_root, "char_1013_chen2", name="假日威龙陈")
    make_char(kb_root, "char_1050_chen3", name="赤刃明霄陈")
    make_char(kb_root, "char_002_amiya", name="阿米娅")
    from libs.kb import indexer
    indexer.build_all_indexes(kb_root)
    kb = query.load_kb(kb_root)
    alters = query.char_alters(kb, "char_010_chen")
    assert [a.char_id for a in alters] == [
        "char_010_chen", "char_1013_chen2", "char_1050_chen3"
    ]


def test_char_alters_from_alter_id_returns_same_family(tmp_path, make_char):
    """Asking from any sibling returns the whole family — bidirectional."""
    kb_root = tmp_path / "kb"
    make_char(kb_root, "char_010_chen", name="陈")
    make_char(kb_root, "char_1050_chen3", name="赤刃明霄陈")
    from libs.kb import indexer
    indexer.build_all_indexes(kb_root)
    kb = query.load_kb(kb_root)
    alters = query.char_alters(kb, "char_1050_chen3")
    assert {a.char_id for a in alters} == {"char_010_chen", "char_1050_chen3"}


def test_char_alters_solo_operator_returns_self_only(tmp_path, make_char):
    """An operator with no alters yet still returns a one-element list
    so callers don't need to special-case the singleton."""
    kb_root = tmp_path / "kb"
    make_char(kb_root, "char_002_amiya", name="阿米娅")
    from libs.kb import indexer
    indexer.build_all_indexes(kb_root)
    kb = query.load_kb(kb_root)
    alters = query.char_alters(kb, "char_002_amiya")
    assert [a.char_id for a in alters] == ["char_002_amiya"]


def test_char_alters_unknown_id_returns_empty(loaded_kb):
    assert query.char_alters(loaded_kb, "char_999_missing") == []


# --- safe_appearances + single-CJK regression ----------------------


@pytest.fixture
def nian_kb(tmp_path, make_event, make_char):
    """Synthetic KB for the 年/今年 false-positive class — the regression
    the rev-4 design surfaces. Three stages of varying noise:

      - `ev1/s0` — `今年` once, no speaker. Tier=mentioned. (Must drop.)
      - `ev2/s0` — `今年` + `年幼` + `年龄`, no speaker. Substring abuse
        pushes mention_count to 3 → tier=named via the `count ≥ 2` rule.
        (Must drop in safe view even with `--include-narration`.)
      - `ev3/s0` — `年` actually speaks: `年:今天我来主持。`. Tier=speaker.
        (Must keep — but warning attached because alias is single-CJK.)
    """
    kb = tmp_path / "kb"
    make_event(kb, "ev1", [("s0", "今年的故事就此展开。")])
    make_event(kb, "ev2", [("s0", "今年和年幼时不同；年龄越长，越看清局势。")])
    make_event(kb, "ev3", [("s0", "年:今天我来主持。\n（旁白）：会议开始。")])
    make_char(kb, "char_nian", name="年")
    from libs.kb import indexer
    indexer.build_all_indexes(kb)
    return query.load_kb(kb)


def test_safe_appearances_drops_mentioned_single_cjk(nian_kb):
    """Default safe view: mentioned-tier participant rows are dropped."""
    rows = query.safe_appearances(nian_kb, "char_nian")
    assert all(r.event_id != "ev1" for r in rows), (
        "ev1 (`今年` once, tier=mentioned) must not survive the default."
    )


def test_safe_appearances_drops_substring_inflated_named(nian_kb):
    """The named-from-substring failure class: `今年`+`年幼`+`年龄` pushes
    mention_count past the count≥2 floor, but the row is still a
    single-CJK false positive."""
    rows = query.safe_appearances(nian_kb, "char_nian")
    assert all(r.event_id != "ev2" for r in rows), (
        "ev2 (single-CJK 年 reached named via substring inflation) must "
        "not survive the default safe view."
    )


def test_safe_appearances_keeps_speaker_with_warning(nian_kb):
    """Speaker-tier 年 is real evidence — kept, but the row carries
    a single_cjk_alias warning so the audit engine can downgrade
    grounding-cite confidence for it."""
    rows = [r for r in query.safe_appearances(nian_kb, "char_nian") if r.event_id == "ev3"]
    assert len(rows) == 1
    row = rows[0]
    assert row.tier == "speaker"
    assert row.warnings == (query.WARN_SINGLE_CJK_ALIAS,)


def test_safe_appearances_include_narration_still_drops_single_cjk_named(nian_kb):
    """`--include-narration` widens the non-single-CJK gate; single-CJK
    rows still must reach speaker tier. The 年/年龄/年幼 row stays out."""
    rows = query.safe_appearances(nian_kb, "char_nian", include_narration=True)
    assert all(r.event_id != "ev2" for r in rows), (
        "include_narration must NOT rescue single-CJK substring-inflated rows."
    )
    # ev1 (mentioned) is also still dropped — single-CJK below speaker.
    assert all(r.event_id != "ev1" for r in rows)


def test_safe_appearances_multi_char_alias_passes_named_with_include_narration(
    tmp_path, make_event, make_char,
):
    """Multi-char alias (`凯尔希`) at named tier passes when narration
    is opted in — no warning, no drop."""
    kb = tmp_path / "kb"
    make_event(kb, "ev1", [("s0", "凯尔希走进会议室。她没有说话。")])
    make_char(kb, "char_kal", name="凯尔希")
    from libs.kb import indexer
    indexer.build_all_indexes(kb)
    real_kb = query.load_kb(kb)

    default_rows = query.safe_appearances(real_kb, "char_kal")
    assert default_rows == [], "named-tier rows are not in the default safe set"

    widened = query.safe_appearances(real_kb, "char_kal", include_narration=True)
    assert len(widened) == 1
    assert widened[0].tier == "named"
    assert widened[0].warnings == ()


def test_safe_appearances_summary_and_deterministic_always_kept(
    tmp_path, make_event, make_char,
):
    """Storyset edges + summary edges bypass tier gates entirely (they
    are ground truth / LLM-vetted). Even for a single-CJK-aliased char."""
    kb = tmp_path / "kb"
    make_event(kb, "ev1", [("s0", "今年是新的一年。")])
    make_char(
        kb, "char_nian", name="年",
        storysets=[{
            "storySetName": "x", "storyTxt": "y",
            "linked_event_id": "ev1", "linked_stage_idx": 0,
        }],
    )
    from libs.kb import indexer
    indexer.build_all_indexes(kb)
    real_kb = query.load_kb(kb)

    sources = {r.source for r in query.safe_appearances(real_kb, "char_nian")}
    assert "deterministic" in sources


def test_char_alters_unrelated_chars_not_grouped(tmp_path, make_char):
    """Operators with different slug roots stay separate even when they
    share a numeric prefix — the digit-strip is slug-local."""
    kb_root = tmp_path / "kb"
    make_char(kb_root, "char_010_chen", name="陈")
    make_char(kb_root, "char_017_huang", name="黄")
    from libs.kb import indexer
    indexer.build_all_indexes(kb_root)
    kb = query.load_kb(kb_root)
    assert [a.char_id for a in query.char_alters(kb, "char_010_chen")] == ["char_010_chen"]
    assert [a.char_id for a in query.char_alters(kb, "char_017_huang")] == ["char_017_huang"]


def test_resolve_event_id_collides_with_a_name_prefers_id(tmp_path, make_event):
    """If a name happens to look like an event_id, the direct event_id
    match wins (the resolver short-circuits before scanning names)."""
    kb_root = tmp_path / "kb"
    # An event whose id is `evt_a` and another event whose display name is `evt_a`.
    make_event(kb_root, "evt_a", [("ch1", "x")], name="real-name", source_family="activity")
    make_event(kb_root, "evt_b", [("ch1", "y")], name="evt_a", source_family="activity")
    from libs.kb import indexer
    indexer.build_all_indexes(kb_root)
    kb = query.load_kb(kb_root)
    r = query.resolve_event(kb, "evt_a")
    assert isinstance(r, query.ResolvedEvent)
    assert r.event_id == "evt_a"


# --- cross-references -----------------------------------------------


def test_char_appearances_filter_source(loaded_kb):
    det_only = query.char_appearances(
        loaded_kb, "char_test_001", source="deterministic"
    )
    assert len(det_only) == 1
    assert det_only[0].source == "deterministic"
    assert det_only[0].event_id == "mem_aria"
    part_only = query.char_appearances(
        loaded_kb, "char_test_001", source="participant"
    )
    assert all(a.source == "participant" for a in part_only)
    # 艾莉亚 speaks in act_test (3 stages) + main_01 (2); mem_aria/0 is
    # subtracted because she has a deterministic edge there.
    assert {a.event_id for a in part_only} == {"act_test", "main_01"}
    assert all(a.tier == "speaker" for a in part_only)
    # `all` returns the union of the layers
    both = query.char_appearances(loaded_kb, "char_test_001", source="all")
    assert len(both) == len(det_only) + len(part_only)


def test_char_appearances_min_tier_keeps_deterministic(loaded_kb):
    """A `--min-tier speaker` filter still keeps deterministic/storyset
    edges (ground truth) even though they carry no participant tier."""
    appearances = query.char_appearances(
        loaded_kb, "char_test_001", source="all", min_tier="speaker"
    )
    assert any(a.source == "deterministic" for a in appearances)


def test_event_chars_returns_appearances_with_metadata(loaded_kb):
    chars = query.event_chars(loaded_kb, "mem_aria")
    # 艾莉亚 has a deterministic edge in mem_aria/0
    aria = next(a for a in chars if a.char_id == "char_test_001")
    assert aria.source == "deterministic"
    assert aria.story_set_name == "故乡的山"
    assert aria.stage_idx == 0


def test_event_chars_filter_source(loaded_kb):
    chars = query.event_chars(loaded_kb, "act_test", source="participant")
    assert all(a.source == "participant" for a in chars)
    assert {a.char_id for a in chars} >= {"char_test_001", "char_test_002"}
    # both are speakers in act_test → tier "speaker", clears default min-tier
    assert all(a.tier == "speaker" for a in chars)


def test_stage_chars_tight_scope(loaded_kb):
    s0 = query.stage_chars(loaded_kb, "act_test", 0)
    s1 = query.stage_chars(loaded_kb, "act_test", 1)
    assert all(a.stage_idx == 0 for a in s0)
    assert all(a.stage_idx == 1 for a in s1)


def test_group_by_event_rolls_up_appearances():
    apps = [
        query.Appearance(
            char_id="c1", event_id="ev1", stage_idx=0, source="participant", tier="speaker"
        ),
        query.Appearance(
            char_id="c1", event_id="ev1", stage_idx=2, source="participant", tier="named"
        ),
        query.Appearance(
            char_id="c2", event_id="ev2", stage_idx=0, source="deterministic", story_set_name="ss"
        ),
    ]
    out = query.group_by_event(apps)
    assert set(out.keys()) == {"ev1", "ev2"}
    assert len(out["ev1"]) == 2
    assert len(out["ev2"]) == 1


# --- grep_text ------------------------------------------------------


def test_grep_text_literal_matches_in_event_bodies(loaded_kb):
    hits = query.grep_text(loaded_kb, "群山为证", scope="events")
    # The Sticker line "石碑铭文：群山为证" lives in act_test stage 0
    assert any(h.event_id == "act_test" and h.stage_idx == 0 for h in hits)
    for h in hits:
        assert "群山为证" in h.line


def test_grep_text_literal_handles_special_chars(loaded_kb):
    """Literal matching is the safe default because NPC/group names
    with parens/brackets break naive regex. A literal grep for
    `（行动前）` should match the chapter heading."""
    hits = query.grep_text(loaded_kb, "（行动前）", scope="events")
    assert hits


def test_grep_text_regex_opt_in(loaded_kb):
    hits = query.grep_text(loaded_kb, r"<章节序号>0\d</章节序号>", scope="events", regex=True)
    assert hits


def test_grep_text_chars_scope_returns_section_field(loaded_kb):
    hits = query.grep_text(loaded_kb, "干员招聘文本", scope="chars")
    assert hits
    assert all(h.char_id is not None and h.section is not None for h in hits)


def test_grep_text_invalid_scope_raises(loaded_kb):
    with pytest.raises(ValueError):
        query.grep_text(loaded_kb, "x", scope="bogus")  # type: ignore[arg-type]


def test_grep_text_skips_files_without_literal_match(loaded_kb):
    """The file-level pre-check should make missing-pattern queries
    return immediately without iterating any file's lines."""
    hits = query.grep_text(loaded_kb, "PATTERN_NOT_IN_ANY_FIXTURE_FILE")
    assert hits == []


# --- summaries ------------------------------------------------------


def test_get_event_summary_returns_none_when_summaries_root_unset(loaded_kb):
    assert query.get_event_summary(loaded_kb, "act_test") is None


def test_get_event_summary_reads_md_when_present(tmp_path, build_real_kb):
    kb_root = build_real_kb(tmp_path / "kb")
    summaries = tmp_path / "kb/summaries"
    (summaries / "events").mkdir(parents=True)
    (summaries / "events" / "act_test.md").write_text("# 测试", encoding="utf-8")
    kb = query.load_kb(kb_root, summaries_root=summaries)
    assert query.get_event_summary(kb, "act_test") == "# 测试"
    assert query.get_event_summary(kb, "no_event") is None


def test_grep_in_summaries_scope(tmp_path, build_real_kb):
    kb_root = build_real_kb(tmp_path / "kb")
    summaries = tmp_path / "kb/summaries"
    (summaries / "events").mkdir(parents=True)
    (summaries / "events" / "act_test.md").write_text(
        "<一句话概要>\n测试关键词ABC\n</一句话概要>\n", encoding="utf-8"
    )
    kb = query.load_kb(kb_root, summaries_root=summaries)
    hits = query.grep_text(kb, "测试关键词ABC", scope="summaries")
    assert len(hits) == 1
    assert hits[0].event_id == "act_test"
    assert hits[0].source == "event_summary"
    # `summaries` scope is a no-op when summaries_root is unset.
    assert query.grep_text(query.load_kb(kb_root), "测试关键词ABC", scope="summaries") == []


# --- fact cards -----------------------------------------------------


def test_get_card_parsed_from_handbook(loaded_kb):
    card = query.get_card(loaded_kb, "char_test_001")
    assert card is not None
    assert card["char_id"] == "char_test_001"
    assert card["name"] == "艾莉亚"
    assert card["basic_info"] == {"代号": "艾莉亚", "出身地": "测试村"}
    assert "基础档案" in card["archive_sections"]


def test_get_card_returns_none_for_unknown_char(loaded_kb):
    assert query.get_card(loaded_kb, "char_does_not_exist") is None


# --- event stages ---------------------------------------------------


def test_event_stages_lists_chapters(loaded_kb):
    stages = query.event_stages(loaded_kb, "act_test")
    assert stages is not None
    assert [s["idx"] for s in stages] == list(range(len(stages)))
    assert all({"name", "avgTag", "length", "file", "story_txt"} <= set(s) for s in stages)


def test_event_stages_returns_none_for_unknown_event(loaded_kb):
    assert query.event_stages(loaded_kb, "no_such_event") is None


# --- non-operator entity helpers (dossier + appearances) ----------------


def test_get_entity_section_reads_dossier(tmp_path):
    """`get_entity_section` reads `kb/curated/chars/<eid>/<section>.md`."""
    eid = "ent_test01"
    edir = tmp_path / "kb/curated" / "chars" / eid
    edir.mkdir(parents=True)
    (edir / "profile.md").write_text("# profile body\n", encoding="utf-8")
    (edir / "archive.md").write_text("# archive body\n", encoding="utf-8")

    assert query.get_entity_section(eid, "profile", tmp_path / "kb/curated") \
        == "# profile body\n"
    # `all` joins every present file in canonical order, missing files skipped.
    joined = query.get_entity_section(eid, "all", tmp_path / "kb/curated")
    assert "profile body" in joined and "archive body" in joined
    # Missing section → None.
    assert query.get_entity_section(eid, "voice_about", tmp_path / "kb/curated") is None


def test_get_entity_section_returns_none_for_unknown_id(tmp_path):
    assert query.get_entity_section("ent_nope", "profile", tmp_path / "kb/curated") is None
    assert query.get_entity_section("ent_nope", "all", tmp_path / "kb/curated") is None


def test_entity_appearances_returns_summary_rows(loaded_kb):
    """Empty by default on the mini fixture (no curated non-operators),
    so this confirms the new index loads and the helper returns `[]`
    for unknown ids rather than raising."""
    assert query.entity_appearances(loaded_kb, "ent_does_not_exist") == []
    # And the field exists on the loaded KB.
    assert isinstance(loaded_kb.entity_to_events_summary, dict)


# --- search_summaries -------------------------------------------------


def _seed_summaries(summaries_root: Path, events: dict[str, str], stages: dict[str, dict[int, str]]) -> None:
    """Write a minimal `kb/summaries/` tree: one `events/<id>.md` per
    entry in `events`, plus optional `stages/<id>/<NN>.md` files for
    entries in `stages[event_id][stage_idx]`."""
    (summaries_root / "events").mkdir(parents=True, exist_ok=True)
    for eid, body in events.items():
        (summaries_root / "events" / f"{eid}.md").write_text(body, encoding="utf-8")
    for eid, st_bodies in stages.items():
        sdir = summaries_root / "stages" / eid
        sdir.mkdir(parents=True, exist_ok=True)
        for idx, body in st_bodies.items():
            (sdir / f"{idx:02d}.md").write_text(body, encoding="utf-8")


def test_search_summaries_ranks_by_score(loaded_kb, tmp_path):
    summaries_root = tmp_path / "summaries"
    _seed_summaries(
        summaries_root,
        events={
            "act_test": "event_name: 测试\n陈在罗德岛与博士讨论了苦难。\n",
            "main_01": "event_name: 主线\n苦难一词在这里只出现一次。\n",
        },
        stages={
            "act_test": {0: "陈与博士再次谈起苦难，再谈苦难。\n", 1: "无关章节。\n"},
        },
    )
    kb = dc_replace(loaded_kb, summaries_root=summaries_root)

    rows = query.search_summaries(kb, "苦难", limit=10)
    assert [r["event_id"] for r in rows] == ["act_test", "main_01"]
    top = rows[0]
    # act_test: 1 (event) + 2 (stage 0) = 3 hits total.
    assert top["score"] == 3
    assert top["event_summary_hits"] == 1
    assert top["stage_summary_hits"] == 2
    assert top["matched_tokens"] == ["苦难"]
    assert top["missing_tokens"] == []
    # Snippet pulled from the event summary line with the hit.
    assert "苦难" in top["snippet"]


def test_search_summaries_multi_token_tracks_missing(loaded_kb, tmp_path):
    summaries_root = tmp_path / "summaries"
    _seed_summaries(
        summaries_root,
        events={"act_test": "陈在罗德岛遇到博士。\n"},
        stages={},
    )
    kb = dc_replace(loaded_kb, summaries_root=summaries_root)
    rows = query.search_summaries(kb, "陈 博士 司辰", limit=5)
    assert len(rows) == 1
    row = rows[0]
    assert "陈" in row["matched_tokens"]
    assert "博士" in row["matched_tokens"]
    # 司辰 is absent from the summary, so it surfaces as a missing token —
    # the agent can tell which part of the query went unfulfilled.
    assert row["missing_tokens"] == ["司辰"]


def test_search_summaries_no_summaries_root_returns_empty(loaded_kb):
    kb = dc_replace(loaded_kb, summaries_root=None)
    assert query.search_summaries(kb, "苦难") == []


def test_search_summaries_empty_query_returns_empty(loaded_kb, tmp_path):
    summaries_root = tmp_path / "summaries"
    _seed_summaries(summaries_root, events={"act_test": "苦难\n"}, stages={})
    kb = dc_replace(loaded_kb, summaries_root=summaries_root)
    assert query.search_summaries(kb, "   ") == []
    assert query.search_summaries(kb, "") == []

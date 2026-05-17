"""Tests for `libs.kb.citations.parse`.

The wiki citation grammar is irregular by design (1500+ distinct surface
forms across `arknights_lore_wiki/data/char_v3/`). The parser is
best-effort: every case here either (a) recovers the structured kind +
name + sub when the surface is recognizable, or (b) preserves the raw
string with a clear per-slot status so the downstream resolver can fall
back to fuzzy lookup / grep. We don't promise to parse every form.

Cases below pull from the three audit targets the rev-4 design lists —
`char_010_chen`, `char_2014_nian`, `char_2025_shu` — plus a few
high-frequency variants surveyed from the wiki corpus.
"""

from __future__ import annotations

from libs.kb import citations


def _only(text):
    """Convenience: assert one segment, return its hint."""
    hints = citations.parse(text)
    assert len(hints) == 1, f"expected single segment, got {len(hints)}: {hints!r}"
    return hints[0]


# --- canonical kind markers -----------------------------------------


def test_event_stage_explicit_kind():
    h = _only("（出自：活动剧情/苦难摇篮）")
    assert h.kind == "event_stage"
    assert h.kind_surface == "活动剧情"
    assert h.name == "苦难摇篮"
    assert h.sub is None
    assert (h.kind_parsed, h.name_parsed, h.sub_parsed) == (True, True, False)


def test_event_stage_with_kind_and_sub_via_middle_dot():
    h = _only("（出自：活动剧情·画中人/夕）")
    assert h.kind == "event_stage"
    assert h.name == "画中人"
    assert h.sub == "夕"


def test_event_stage_with_colon_after_kind():
    """Wild-form citation: `出自活动：X/Y`. The colon after the kind
    marker is a separator (matches the `出自:` lead form), not part of
    the event name. Pre-fix this parsed as `name=':X'` and the resolver
    silently missed the event."""
    h = _only("（出自活动：十字路口/生意经）")
    assert h.kind == "event_stage"
    assert h.kind_surface == "活动"
    assert h.name == "十字路口"
    assert h.sub == "生意经"
    # Half-width colon variant.
    h2 = _only("（出自活动:十字路口/生意经）")
    assert (h2.name, h2.sub) == ("十字路口", "生意经")


def test_event_with_quoted_name():
    h = _only("（出自活动《怀黍离》）")
    assert h.kind == "event_stage"
    assert h.kind_surface == "活动"
    assert h.name == "怀黍离"


def test_module_quoted_name():
    h = _only("（出自模组\"钦天司时\"）")
    assert h.kind == "module"
    assert h.name == "钦天司时"


def test_char_section_kind_only():
    """`(出自：干员档案)` with no name attached — the citation tells us
    the source kind but expects the consumer to use the wiki page's
    own char as the target."""
    h = _only("（出自：干员档案）")
    assert h.kind == "char_section"
    assert h.kind_parsed is True
    assert h.name is None
    assert h.name_parsed is False


def test_char_section_with_explicit_target():
    """`赤刃明霄陈` is `char_1050_chen3` — the audit cite refers to a
    *different* operator's archive than the wiki page subject."""
    h = _only("（出自：干员档案/赤刃明霄陈）")
    assert h.kind == "char_section"
    assert h.name == "赤刃明霄陈"


def test_event_summary_via_suffix():
    """The 总结 suffix promotes kind from event_stage → event_summary."""
    h = _only("（出自《人们，我们》档案总结）")
    assert h.kind == "event_summary"
    assert h.name == "人们，我们"


def test_event_summary_via_trivia_suffix():
    h = _only("（出自《镜中集》相关trivia）")
    assert h.kind == "event_summary"
    assert h.name == "镜中集"


def test_handbook_section_by_name():
    """`《基础档案》` is a known handbook section surface — kind is set
    to char_section even without a `干员档案` prefix."""
    h = _only("（出自《基础档案》）")
    assert h.kind == "char_section"
    assert h.name == "基础档案"


# --- bare / kind-elided forms ---------------------------------------


def test_bare_event_name_no_kind_marker():
    """`（出自：怀黍离）` — kind cannot be determined from the surface
    alone, but name is recovered. Downstream resolver tries the event
    table on the name."""
    h = _only("（出自：怀黍离）")
    assert h.kind == "unknown"
    assert h.name == "怀黍离"
    assert h.kind_parsed is False
    assert h.name_parsed is True


def test_event_with_unrecognized_sub_format():
    """Timestamp-style sub (`07下·乱局`) — sub is recovered verbatim;
    we don't try to canonicalize stage numbering at the parser layer."""
    h = _only("（出自：将进酒/07下·乱局）")
    assert h.name == "将进酒"
    assert h.sub == "07下·乱局"
    assert h.kind == "unknown"


def test_hyphen_separator_within_quoted_name():
    """`《X - Y》` with the space-hyphen-space separator inside the
    quotes — name=X, sub=Y."""
    h = _only("（出自《雪山降临1101 - 凛刃出匣》）")
    assert h.name == "雪山降临1101"
    assert h.sub == "凛刃出匣"


# --- ASCII-quote balancing -----------------------------------------


def test_ascii_quote_pair_balanced_as_brackets():
    """Wiki occasionally uses ASCII `"..."`; the parser pairs them up
    (1st → `《`, 2nd → `》`) before extracting."""
    h = _only("(出自活动\"恶兆湍流\"/章节\"窥冠冕者\")")
    assert h.kind == "event_stage"
    assert h.name == "恶兆湍流"
    assert h.sub == "窥冠冕者"


def test_ascii_quote_chapter_marker_form():
    """`活动"X" 章节"Y"` (whitespace between, no `/`)."""
    h = _only("（出自活动\"雪山降临1101\" 章节\"凛刃出匣\"）")
    assert h.kind == "event_stage"
    assert h.name == "雪山降临1101"
    assert h.sub == "凛刃出匣"


# --- multi-target citations ----------------------------------------


def test_multi_cite_split_on_semicolon():
    """Wiki occasionally batches citations with `；`."""
    hints = citations.parse("（出自：将进酒/07下·乱局；活动剧情/嘈杂的天空）")
    assert len(hints) == 2
    assert hints[0].name == "将进酒"
    assert hints[0].sub == "07下·乱局"
    assert hints[1].name == "嘈杂的天空"
    assert hints[1].kind == "event_stage"


def test_multi_cite_split_on_cjk_comma():
    """`、` is the more common multi-target separator."""
    hints = citations.parse("（出自《基础档案》、《银灰证章》模组描述）")
    assert len(hints) == 2
    assert hints[0].kind == "char_section"
    assert hints[0].name == "基础档案"
    assert hints[1].kind == "module"
    assert hints[1].name == "银灰证章"


# --- non-citation / degraded inputs ---------------------------------


def test_no_citation_marker_returns_empty():
    """Plain prose with no `出自` → empty list, not a degraded parse."""
    assert citations.parse("这只是普通文本。") == []


def test_empty_input_returns_empty():
    assert citations.parse("") == []
    assert citations.parse("（出自）") == []


def test_raw_string_preserved_on_first_segment():
    """`raw` keeps the full input (with brackets / colons / multi-cite
    siblings) so the consumer can grep / display the original."""
    hints = citations.parse("（出自：活动剧情/苦难摇篮）")
    assert hints[0].raw == "（出自：活动剧情/苦难摇篮）"

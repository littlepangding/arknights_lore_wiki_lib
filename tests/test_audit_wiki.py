"""Tests for `libs.kb.audit_wiki`.

Covers (i) wiki tag + claim parsing, (ii) each deterministic pass on
focused fixtures, and (iii) the markdown report renderer. The LLM
claim_grounding pass is not exercised here — that lives in
test_audit_claim.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs.kb import audit_wiki, paths, query
from libs.kb.audit_wiki import (
    Finding, ParsedClaim, ParsedWiki,
    pass_card_check, pass_entity_diff, pass_relation_navigation,
    pass_tags, pass_xref, parse_claims, parse_wiki, render_report,
)


# --- fixture helpers (reuse the test_source_pack mini-KB shape) ---


def _write_event(
    kb_root: Path, event_id: str, name: str,
    stages: list[tuple[str, str]], *,
    entry_type: str = "ACTIVITY", source_family: str = "activity",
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
    (ev_dir / "event.json").write_text(json.dumps({
        "event_id": event_id, "name": name, "entryType": entry_type,
        "source_family": source_family, "stages": stage_records,
        "total_length": sum(s["length"] for s in stage_records),
        "storyTxt_prefixes": [f"activities/{event_id}"],
    }, ensure_ascii=False), encoding="utf-8")


def _write_char(
    kb_root: Path, char_id: str, name: str, sections: dict[str, str],
    *, card: dict | None = None,
) -> None:
    cdir = paths.char_dir(kb_root, char_id)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "manifest.json").write_text(json.dumps({
        "char_id": char_id, "name": name, "aliases": [],
        "sections": list(sections),
    }, ensure_ascii=False), encoding="utf-8")
    for sec, body in sections.items():
        (cdir / f"{sec}.txt").write_text(body, encoding="utf-8")
    if card is not None:
        (cdir / "card.json").write_text(
            json.dumps(card, ensure_ascii=False), encoding="utf-8"
        )


def _write_indexes(
    kb_root: Path, *,
    deterministic=None, participant=None, summary=None,
    event_to_chars=None, alias_to_char_ids=None,
) -> None:
    idx = paths.indexes_root(kb_root)
    idx.mkdir(parents=True, exist_ok=True)
    for fname, val in [
        ("char_to_events_deterministic.json", deterministic or {}),
        ("char_to_events_participant.json", participant or {}),
        ("char_to_events_summary.json", summary or {}),
        ("event_to_chars.json", event_to_chars or {}),
        ("events_by_family.json", {f: [] for f in paths.FAMILIES}),
        ("stage_table.json", []),
        ("char_table.json", []),
        ("char_alias.json", {"alias_to_char_ids": alias_to_char_ids or {}}),
    ]:
        (idx / fname).write_text(json.dumps(val), encoding="utf-8")


# --- wiki + claim parsing --------------------------------------


SAMPLE_WIKI = """<time>2026-01-01</time>
<version>None</version>
<ID>char_010_chen</ID>
<名称>
陈
</名称>

<其他名称>
老陈;赤刃明霄陈
</其他名称>

<简要介绍>
陈出身大炎权贵陈氏家族，毕业于维多利亚皇家近卫学校。
</简要介绍>

<相关角色>
魏彦吾：陈的舅舅。
塔露拉：陈的姐姐。
不存在的角色：占位条目。
</相关角色>

<详细介绍>
陈的生平轨迹是其对公义二字理解不断升华的过程。
</详细介绍>

<剧情高光>
1. **决绝的别离之夜**：陈公开感染者身份。
> "我已经没必要再瞒下去了。" (出自：活动剧情/苦难摇篮)

2. **多索雷斯的逆袭**：陈与林雨霞共骑自行车。
(出自：活动总结/多索雷斯假日)
</剧情高光>

<战斗表现>
陈的核心战斗力源于赤霄剑法。
1. **赤霄意图**：意志之剑。
2. **巅峰战力**：
- 玉门断电：仅凭书刀。(出自：干员档案/赤刃明霄陈)
</战斗表现>

<相关活动>
苦难摇篮：陈公开感染者身份。
不存在的事件：占位。
</相关活动>

<trivia>
1. 一些小事。
</trivia>

<角色点评>
陈是一个在坚硬外壳下包裹着炽热灵魂的角色。
</角色点评>"""


def test_parse_wiki_extracts_tags() -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    assert wiki.char_id == "char_010_chen"
    assert wiki.name == "陈"
    assert "魏彦吾" in wiki.tags["相关角色"]
    assert "苦难摇篮" in wiki.tags["相关活动"]


def test_parse_claims_numbered_with_inline_cite() -> None:
    claims = parse_claims(
        """1. **决绝的别离之夜**：陈公开感染者身份。
> "我已经没必要再瞒下去了。" (出自：活动剧情/苦难摇篮)""",
        section="剧情高光",
    )
    assert len(claims) == 1
    c = claims[0]
    assert c.section == "剧情高光"
    assert c.idx == 1
    assert c.title == "决绝的别离之夜"
    assert "我已经没必要" in c.prose
    assert c.citation == "（出自：活动剧情/苦难摇篮）"


def test_parse_claims_sub_bullets_become_their_own_claims() -> None:
    """The `<战斗表现>` section has numbered parents with `-` sub-items;
    each sub-bullet carries its own citation, so the parser splits them."""
    claims = parse_claims(
        """1. **赤霄意图**：意志之剑。
2. **巅峰战力**：
- 玉门断电：仅凭书刀。(出自：干员档案/赤刃明霄陈)
- 高阶将领：天喟剑势。(出自：活动剧情/登临意)""",
        section="战斗表现",
    )
    # 4 claims: 2 numbered + 2 sub-bullets
    assert len(claims) == 4
    assert claims[0].title == "赤霄意图"
    assert claims[1].title == "巅峰战力"
    assert "玉门断电" in claims[2].prose
    assert claims[2].citation == "（出自：干员档案/赤刃明霄陈）"
    assert claims[3].citation == "（出自：活动剧情/登临意）"


def test_parse_claims_full_width_paren() -> None:
    """Wiki citations often use full-width parens; the parser handles both."""
    claims = parse_claims(
        "1. 一些事。（出自：活动剧情/苦难摇篮）",
        section="trivia",
    )
    assert len(claims) == 1
    assert claims[0].citation == "（出自：活动剧情/苦难摇篮）"


def test_all_claims_runs_every_section() -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    all_c = audit_wiki.all_claims(wiki)
    sections = {c.section for c in all_c}
    assert sections == {"剧情高光", "战斗表现", "trivia"}


# --- pass_tags --------------------------------------------------


def test_pass_tags_missing_and_empty() -> None:
    text = "<ID>char_x</ID>\n<名称>X</名称>\n<简要介绍></简要介绍>"
    wiki = parse_wiki(Path("/x/x.txt"), text)
    findings = pass_tags(wiki)
    codes = {f.code for f in findings}
    assert "empty_tag" in codes or "missing_tag" in codes


def test_pass_tags_clean_wiki_produces_none() -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    findings = pass_tags(wiki)
    # SAMPLE_WIKI has every required tag with a non-empty body.
    assert findings == []


# --- pass_xref --------------------------------------------------


@pytest.fixture
def small_kb(tmp_path: Path) -> query.KB:
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act31side", "苦难摇篮", [("ch01", "陈：恩怨两消。")])
    _write_event(kb_root, "act99side", "多索雷斯假日", [("ch01", "陈与林雨霞共骑自行车。")])
    _write_char(kb_root, "char_010_chen", "陈", {
        "profile": "陈的招募档案。",
        "archive": "陈出身陈氏家族。",
    }, card={
        "char_id": "char_010_chen", "name": "陈",
        "appellation": "Ch'en", "nationId": "lungmen",
    })
    _write_char(kb_root, "char_011_wei", "魏彦吾", {
        "profile": "魏彦吾的招募档案。",
        "archive": "魏彦吾的旧档案。",
    })
    _write_char(kb_root, "char_012_talu", "塔露拉", {
        "profile": "塔露拉的招募档案。",
    })
    _write_indexes(
        kb_root,
        deterministic={
            "char_010_chen": [
                {"event_id": "act31side", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "苦难摇篮"},
            ],
            "char_011_wei": [
                {"event_id": "act31side", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "苦难摇篮"},
            ],
        },
        event_to_chars={
            "act31side": [
                {"char_id": "char_010_chen", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "苦难摇篮"},
                {"char_id": "char_011_wei", "stage_idx": 0,
                 "source": "participant", "tier": "speaker",
                 "spoke_lines": 5, "matched_aliases": ["魏彦吾"]},
            ],
        },
        alias_to_char_ids={"陈": ["char_010_chen"]},
    )
    return query.load_kb(kb_root)


def test_pass_xref_flags_unresolved_char_and_event(small_kb: query.KB) -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    findings = pass_xref(wiki, small_kb)
    codes = {f.code for f in findings}
    assert "unresolved_char" in codes
    assert "unresolved_event" in codes
    char_misses = {f.detail["name"] for f in findings if f.code == "unresolved_char"}
    assert "不存在的角色" in char_misses
    event_misses = {f.detail["name"] for f in findings if f.code == "unresolved_event"}
    assert "不存在的事件" in event_misses


# --- pass_entity_diff -----------------------------------------


def test_pass_entity_diff_flags_omitted_speaker(small_kb: query.KB) -> None:
    """The sample wiki lists `苦难摇篮` in `<相关活动>` but doesn't
    mention 魏彦吾 anywhere. Wait — actually魏彦吾 *is* in
    <相关角色>, so this test instead targets a different event."""
    # Build a wiki that lists `苦难摇篮` but never mentions 魏彦吾.
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>陈是龙门警司。</简要介绍>
<相关角色>陈本人无亲属。</相关角色>
<详细介绍>陈在龙门工作。</详细介绍>
<剧情高光>1. **A**：B。</剧情高光>
<战斗表现>陈强。</战斗表现>
<相关活动>苦难摇篮：陈在场。</相关活动>
<trivia>1. 一事。</trivia>
<角色点评>不错。</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_entity_diff(wiki, small_kb)
    omitted = {f.detail["missing_display"] for f in findings
               if f.code == "page_omits_source_speaker"}
    # 魏彦吾 is a speaker in act31side but never named on the page.
    assert "魏彦吾" in omitted


# --- pass_card_check ----------------------------------------


def test_pass_card_check_surfaces_card(small_kb: query.KB) -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    findings = pass_card_check(wiki, small_kb)
    assert len(findings) == 1
    f = findings[0]
    assert f.code == "card_summary"
    assert f.detail["card_nationId"] == "lungmen"


def test_pass_card_check_no_card_emits_info(small_kb: query.KB) -> None:
    """A char with no card.json should emit a single info finding."""
    wiki_text = SAMPLE_WIKI.replace("char_010_chen", "char_011_wei")
    wiki = parse_wiki(Path("/x/char_011_wei.txt"), wiki_text)
    findings = pass_card_check(wiki, small_kb)
    assert any(f.code == "no_card" for f in findings)


# --- pass_relation_navigation -----------------------------------


def test_pass_relation_navigation_bake_empty(small_kb: query.KB) -> None:
    """With an empty relation bake, every <相关角色> entry surfaces as
    `bake_missing` — and there are no `page_missing` rows (the bake
    has nothing)."""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    findings = pass_relation_navigation(wiki, small_kb)
    codes = {f.code for f in findings}
    assert codes == {"bake_missing"}


# --- render_report --------------------------------------


def test_render_report_includes_sections() -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    findings = [
        Finding(pass_name="xref", severity="warn", code="unresolved_event",
                message="`X` does not resolve", detail={"name": "X"}),
        Finding(pass_name="card_check", severity="info", code="card_summary",
                message="card vs summary", detail={"char_id": "char_010_chen"}),
    ]
    claim = ParsedClaim(section="剧情高光", idx=1, title="T",
                        prose="P", citation="（出自：活动剧情/X）")
    verdict_rows = [
        {"claim": claim,
         "verdict": {
             "claim": "P", "verdict": "有依据",
             "evidence_quote": "Q", "note": "N",
             "quote_in_pack": True,
             "grounding_cite": {
                 "kind": "event_stage", "event_id": "e1",
                 "stage_idx": 0, "stage_name": "s",
                 "line_no": 3, "line_text": "Q",
             },
             "raw_response": "", "model": "m", "backend": "b",
             "parse_warnings": [],
         }},
    ]
    md = render_report(wiki, findings, verdict_rows,
                       timestamp="2026-05-16T12:00", backend="b", model="m")
    assert "char_010_chen" in md
    assert "xref" in md
    assert "card_check" in md
    assert "决绝" in md or "T" in md  # the title or section header
    assert "event:e1:stage:00:line 3" in md


def test_render_report_skipped_claim_shows_reason() -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    claim = ParsedClaim(section="trivia", idx=1, title=None,
                        prose="P", citation=None)
    md = render_report(
        wiki, [],
        [{"claim": claim, "verdict": None, "skipped_reason": "no-llm"}],
        timestamp="t", backend=None, model=None,
    )
    assert "skipped" in md
    assert "no-llm" in md

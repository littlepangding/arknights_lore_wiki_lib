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
    *, card: dict | None = None, aliases: list[str] | None = None,
) -> None:
    cdir = paths.char_dir(kb_root, char_id)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "manifest.json").write_text(json.dumps({
        "char_id": char_id, "name": name, "aliases": aliases or [],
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


def test_parse_claims_bold_heading_no_marker_amiya_style() -> None:
    """Live amiya / kalts wiki style: `**title (出自《X》)：**` followed
    by a body paragraph, no numbered/bullet wrapper. Production audit
    found 8/10 pages returning 0 claims because this format wasn't
    recognised."""
    claims = parse_claims(
        """**面对萨卡兹众魂，挑战被预言的命运（出自《恶兆湍流》·《幻境迁流》）：**
在昏迷的梦境中，阿米娅直面萨卡兹众魂与预言中"毁灭大地的魔王"的幻象。

**特蕾西娅传承王冠，阿米娅成为魔王（出自《慈悲灯塔》·《万千愿景》）：**
在内化宇宙的巴别塔顶端，阿米娅继承特蕾西娅的全部意志。""",
        section="剧情高光",
    )
    assert len(claims) == 2
    assert claims[0].title == "面对萨卡兹众魂，挑战被预言的命运"
    assert "《恶兆湍流》" in (claims[0].citation or "")
    assert "在昏迷的梦境中" in claims[0].prose
    assert claims[1].title == "特蕾西娅传承王冠，阿米娅成为魔王"
    assert "《慈悲灯塔》" in (claims[1].citation or "")


def test_parse_claims_indented_asterisk_bullets_surtr_style() -> None:
    """Live surtr/theresa/ifrit style: `    *   **label**：` with leading
    indentation + multi-space padding after the bullet glyph."""
    claims = parse_claims(
        '    *   **目标明确**："这次任务地点有我想去确认的东西。"\n'
        '    *   **记忆涌现**："这条路，我好像有印象。"\n'
        '    *   **强行突破**："你们都先让开！"',
        section="剧情高光",
    )
    assert len(claims) == 3
    assert claims[0].title == "目标明确"
    assert "这次任务地点" in claims[0].prose
    assert claims[2].title == "强行突破"


def test_parse_claims_dash_bullets_with_inside_colon_chen_xiu_qing_style() -> None:
    """`-   **title：** body` — colon inside bold, padded bullet."""
    claims = parse_claims(
        """-   **初识云青萍时的震惊与羞愧：** "画旁的注解尖锐地指出了他应对那一记阴招的失策。"
-   **执意拜师的坚定：** 在云青萍解释自己并非剑客后，陈锈清仍两次行大礼。""",
        section="剧情高光",
    )
    assert len(claims) == 2
    assert claims[0].title == "初识云青萍时的震惊与羞愧"
    assert "画旁的注解" in claims[0].prose
    assert claims[1].title == "执意拜师的坚定"


def test_parse_claims_bold_heading_with_body_on_next_line_theresa_style() -> None:
    """Live theresa style: `*   **title**\\n    body... (出自X)`. Title
    has no trailing colon on the heading line; body paragraph follows
    on the next indented line."""
    claims = parse_claims(
        """*   **巴别塔的宏伟愿景**
    在疤痕商场，特蕾西娅向特雷西斯描绘了她心中巴别塔的理想。 (出自《巴别塔》/《宏伟愿景》)

*   **临终前对感染者的慰藉**
    特蕾西娅亲自跪在垂死的感染者身边。 (出自《巴别塔》/《灯火闪烁不定》)""",
        section="剧情高光",
    )
    assert len(claims) == 2
    assert claims[0].title == "巴别塔的宏伟愿景"
    assert "在疤痕商场" in claims[0].prose
    assert "《巴别塔》/《宏伟愿景》" in (claims[0].citation or "")


def test_parse_claims_no_markers_falls_back_to_line_split_ifrit_style() -> None:
    """Live ifrit / NPC style: no markers at all, one claim per line."""
    claims = parse_claims(
        """伊芙利特在梦中被纯白的环境环绕。(战地秘闻)
她在罗德岛据点遇袭时主动请战："交给我！"(孤星)
她及时阻止了军方特工引爆炸弹。(孤星)""",
        section="剧情高光",
    )
    assert len(claims) == 3
    assert "伊芙利特在梦中" in claims[0].prose
    assert "罗德岛据点" in claims[1].prose
    assert claims[2].idx == 3


def test_parse_claims_no_markers_blank_line_split() -> None:
    """No markers, but blank-line-separated paragraphs — each paragraph
    is one claim, multi-line bodies preserved."""
    claims = parse_claims(
        """第一段第一行。
第一段第二行。

第二段第一行。
第二段第二行。""",
        section="trivia",
    )
    assert len(claims) == 2
    assert "第一段第二行" in claims[0].prose
    assert "第二段第一行" in claims[1].prose


def test_parse_claims_bullets_in_jq_section() -> None:
    """Production fix: `-`/`*` bullets must now split claims in 剧情高光
    too (the live texas wiki uses dashes as the only marker)."""
    claims = parse_claims(
        """- 在《使命必达》中，面对黑帮成员，德克萨斯冷静回应。
对话节选见原文。
- 在《使命必达》中，向恩里科建议如何在龙门生存。
对话节选见原文。""",
        section="剧情高光",
    )
    assert len(claims) == 2
    assert "黑帮成员" in claims[0].prose
    assert "恩里科" in claims[1].prose


def test_all_claims_runs_every_section() -> None:
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), SAMPLE_WIKI)
    all_c = audit_wiki.all_claims(wiki)
    sections = {c.section for c in all_c}
    assert sections == {"详细介绍", "剧情高光", "战斗表现", "trivia"}


def test_parse_claims_详细介绍_heading_blocks_drops_preamble() -> None:
    """Live 银灰 / amiya 详细介绍 style: a biographical preamble paragraph
    followed by 4–5 `**heading**` blocks. The preamble must be dropped
    (it's narrative scene-setting, not a verifiable claim) and each
    heading-led block becomes one prose-rich claim — that's the unit
    the LLM grades for event-conflation."""
    body = (
        "恩希欧迪斯的概述段落，不应该成为一条单独的claim。\n"
        "\n"
        "**早年经历与家族担当**\n"
        "银灰少年时父母身亡，扛起家族重担。\n"
        "\n"
        "**雪山事变：一场精密的政治博弈**\n"
        "1101年的冬天，谢拉格迎来了一系列事件。\n"
        "他先是预言了维多利亚内战，然后部署了诺希斯的决裂戏码。"
    )
    claims = parse_claims(body, section="详细介绍")
    assert len(claims) == 2
    assert claims[0].title == "早年经历与家族担当"
    assert "父母身亡" in claims[0].prose
    assert "概述段落" not in claims[0].prose
    assert claims[1].title == "雪山事变：一场精密的政治博弈"
    assert "诺希斯的决裂戏码" in claims[1].prose


def test_parse_claims_详细介绍_paragraph_fallback() -> None:
    """Live chen / cqbw / surtr 详细介绍 style: no `**heading**` markers,
    just blank-line-separated paragraphs. Each paragraph is one claim
    via the blank-line fallback path."""
    body = (
        "陈是龙门近卫局警司，性格严苛。\n"
        "\n"
        "她与博士在切尔诺伯格相识，并加入罗德岛。\n"
        "\n"
        "她在多索雷斯事件中与林雨霞共骑自行车。"
    )
    claims = parse_claims(body, section="详细介绍")
    assert len(claims) == 3
    assert "警司" in claims[0].prose
    assert "切尔诺伯格" in claims[1].prose
    assert "林雨霞" in claims[2].prose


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


def test_pass_xref_splits_composite_related_activity(small_kb: query.KB) -> None:
    """Wiki sometimes packs several events into one `<相关活动>` bullet
    (`A/B/C：shared description`). Each name must resolve independently;
    a literal `A/B/C` join was producing one spurious unresolved_event."""
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>无</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>
苦难摇篮/此地之外：两个事件被合并成一行。
</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_xref(wiki, small_kb)
    event_misses = {f.detail["name"] for f in findings if f.code == "unresolved_event"}
    # Pre-fix the resolver saw `苦难摇篮/此地之外` as one name and emitted
    # one unresolved-event finding. After the split, both names go to
    # the resolver — `苦难摇篮` exists in the fixture; the other does
    # not, so only the truly unknown event surfaces.
    assert "苦难摇篮/此地之外" not in event_misses
    assert "苦难摇篮" not in event_misses


def test_pass_xref_allowlists_doctor(small_kb: query.KB) -> None:
    """P1-5: `博士` is the player character — never an operator, never
    in the entity layer — but appears on every wiki page. The allowlist
    keeps it from producing a per-page `unresolved_char` finding."""
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>
博士：旧友。
</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>无</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_xref(wiki, small_kb)
    names_unresolved = {f.detail["name"] for f in findings if f.code == "unresolved_char"}
    assert "博士" not in names_unresolved


def test_pass_xref_resolves_via_entity_layer(tmp_path: Path) -> None:
    """P1-5: a name that's not an operator (no row in `character_table`)
    should still resolve when it's a curated entity — `特蕾西娅` /
    `塔露拉` / `霜星` etc. were producing per-page false `unresolved_char`
    findings before the entity layer joined the resolver chain."""
    import json
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act1", "X", [("ch01", "x")])
    _write_char(kb_root, "char_010_chen", "陈", {})
    _write_indexes(kb_root)
    # Seed the entity layer with 特蕾西娅 as an NPC.
    (kb_root / "entities.jsonl").write_text(
        json.dumps({
            "id": "ent_teresia",
            "entity_type": "npc",
            "canonical_name": "特蕾西娅",
            "aliases": ["特蕾西娅"],
        }, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    kb = query.load_kb(kb_root)
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>
特蕾西娅：旧主。
</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>无</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_xref(wiki, kb)
    names_unresolved = {f.detail["name"] for f in findings if f.code == "unresolved_char"}
    assert "特蕾西娅" not in names_unresolved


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


def test_pass_entity_diff_alias_mentioned_suppresses_finding(tmp_path: Path) -> None:
    """The wiki frequently uses an alias instead of the manifest's
    canonical `name` field (`陈晖洁` for chen, `Logos` for 逻各斯,
    `维什戴尔` for W). Before this fix, entity_diff only checked the
    canonical name — so every page that referenced a co-speaker by an
    alias produced a false-positive `page_omits_source_speaker`.
    Amiya's audit alone showed ~100 such findings; this test pins the
    behaviour with chen on amiya."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "main_8", "怒号光明", [("ch01", "陈：text")])
    _write_char(kb_root, "char_002_amiya", "阿米娅", {})
    _write_char(
        kb_root, "char_010_chen", "陈", {},
        aliases=["陈", "Ch'en", "陈晖洁", "陈警司"],
    )
    _write_indexes(
        kb_root,
        deterministic={
            "char_002_amiya": [{"event_id": "main_8", "stage_idx": 0,
                                "source": "deterministic", "story_set_name": "怒号光明"}],
            "char_010_chen": [{"event_id": "main_8", "stage_idx": 0,
                               "source": "deterministic", "story_set_name": "怒号光明"}],
        },
        event_to_chars={
            "main_8": [
                {"char_id": "char_002_amiya", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "怒号光明"},
                {"char_id": "char_010_chen", "stage_idx": 0, "source": "participant",
                 "tier": "speaker", "spoke_lines": 82, "matched_aliases": ["陈"]},
            ],
        },
        alias_to_char_ids={"阿米娅": ["char_002_amiya"], "陈": ["char_010_chen"]},
    )
    kb = query.load_kb(kb_root)
    wiki_text = """<ID>char_002_amiya</ID>
<名称>阿米娅</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>
陈晖洁：龙门近卫局高级警司。
</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>怒号光明：阿米娅与陈并肩作战。</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_002_amiya.txt"), wiki_text)
    findings = pass_entity_diff(wiki, kb)
    omitted = {f.detail["missing_display"] for f in findings
               if f.code == "page_omits_source_speaker"}
    # The wiki names chen via the alias `陈晖洁` — entity_diff must
    # honour that even though `mf.get("name")` is the bare `陈`.
    assert "陈" not in omitted


def test_pass_entity_diff_single_char_name_collision(tmp_path: Path) -> None:
    """A single-CJK-char display name (`年`) was being suppressed via
    raw substring against words like `今年` / `年轻` in the haystack,
    hiding real omissions. The boundary-aware mention check requires a
    non-CJK boundary so the suppression only fires on standalone-name
    mentions."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act31side", "苦难摇篮", [("ch01", "陈：text")])
    _write_char(kb_root, "char_010_chen", "陈", {})
    _write_char(kb_root, "char_2014_nian", "年", {})
    _write_indexes(
        kb_root,
        deterministic={
            "char_010_chen": [{"event_id": "act31side", "stage_idx": 0,
                               "source": "deterministic", "story_set_name": "苦难摇篮"}],
            "char_2014_nian": [{"event_id": "act31side", "stage_idx": 0,
                                "source": "deterministic", "story_set_name": "苦难摇篮"}],
        },
        event_to_chars={
            "act31side": [
                {"char_id": "char_010_chen", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "苦难摇篮"},
                {"char_id": "char_2014_nian", "stage_idx": 0, "source": "participant",
                 "tier": "speaker", "spoke_lines": 18, "matched_aliases": ["年"]},
            ],
        },
        alias_to_char_ids={"陈": ["char_010_chen"], "年": ["char_2014_nian"]},
    )
    kb = query.load_kb(kb_root)
    # `今年` and `年龄` appear in body prose but the name `年` is never
    # named as a related char. Pre-fix the substring check matched `年`
    # inside `今年` and suppressed the finding.
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>陈今年三十岁，年龄不大。</简要介绍>
<相关角色>无</相关角色>
<详细介绍>陈很年轻。</详细介绍>
<剧情高光>1. **A**：B</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>苦难摇篮：陈在场。</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_entity_diff(wiki, kb)
    omitted = {f.detail["missing_display"] for f in findings
               if f.code == "page_omits_source_speaker"}
    assert "年" in omitted


# --- pass_card_check ----------------------------------------


def test_pass_entity_diff_suppresses_low_line_speakers(tmp_path: Path) -> None:
    """P1-3: a co-speaker with <3 lines should not be flagged at all,
    and 3-9 lines should downgrade to `info` (not `warn`). 70-85% of
    Plan D findings on every page were low-line speakers — the dominant
    noise source."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act31side", "苦难摇篮", [("ch01", "陈：text")])
    _write_char(kb_root, "char_010_chen", "陈", {})
    _write_char(kb_root, "char_a", "重要角色", {})  # 12 lines
    _write_char(kb_root, "char_b", "客串角色", {})  # 6 lines
    _write_char(kb_root, "char_c", "微不足道", {})  # 1 line
    _write_indexes(
        kb_root,
        deterministic={
            "char_010_chen": [{"event_id": "act31side", "stage_idx": 0,
                               "source": "deterministic", "story_set_name": "苦难摇篮"}],
        },
        event_to_chars={
            "act31side": [
                {"char_id": "char_010_chen", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "苦难摇篮"},
                {"char_id": "char_a", "stage_idx": 0, "source": "participant",
                 "tier": "speaker", "spoke_lines": 12, "matched_aliases": ["重要角色"]},
                {"char_id": "char_b", "stage_idx": 0, "source": "participant",
                 "tier": "speaker", "spoke_lines": 6, "matched_aliases": ["客串角色"]},
                {"char_id": "char_c", "stage_idx": 0, "source": "participant",
                 "tier": "speaker", "spoke_lines": 1, "matched_aliases": ["微不足道"]},
            ],
        },
        alias_to_char_ids={"陈": ["char_010_chen"]},
    )
    kb = query.load_kb(kb_root)
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>无</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. **A**：B</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>苦难摇篮：陈在场。</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_entity_diff(wiki, kb)
    by_display = {f.detail["missing_display"]: f for f in findings
                  if f.code == "page_omits_source_speaker"}
    # 12 lines → warn; 6 lines → info; 1 line → suppressed.
    assert by_display["重要角色"].severity == "warn"
    assert by_display["客串角色"].severity == "info"
    assert "微不足道" not in by_display


def test_pass_entity_diff_dedups_alters_of_target(tmp_path: Path) -> None:
    """P1-3: an alter of the target (chen → chen2 → chen3) should not
    be reported as a missing co-speaker."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act31side", "苦难摇篮", [("ch01", "X")])
    _write_char(kb_root, "char_010_chen", "陈", {})
    _write_char(kb_root, "char_1013_chen2", "假日威龙陈", {})
    _write_indexes(
        kb_root,
        deterministic={
            "char_010_chen": [{"event_id": "act31side", "stage_idx": 0,
                               "source": "deterministic", "story_set_name": "苦难摇篮"}],
        },
        event_to_chars={
            "act31side": [
                {"char_id": "char_010_chen", "stage_idx": 0,
                 "source": "deterministic", "story_set_name": "苦难摇篮"},
                {"char_id": "char_1013_chen2", "stage_idx": 0, "source": "participant",
                 "tier": "speaker", "spoke_lines": 15,
                 "matched_aliases": ["假日威龙陈"]},
            ],
        },
        alias_to_char_ids={"陈": ["char_010_chen"]},
    )
    kb = query.load_kb(kb_root)
    wiki_text = """<ID>char_010_chen</ID>
<名称>陈</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>无</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>苦难摇篮：陈在场。</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_010_chen.txt"), wiki_text)
    findings = pass_entity_diff(wiki, kb)
    missing = {f.detail["missing_display"] for f in findings
               if f.code == "page_omits_source_speaker"}
    assert "假日威龙陈" not in missing  # alter is part of the family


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


def test_pass_relation_navigation_npc_emits_granular_infos(tmp_path: Path) -> None:
    """P1-6 (v2): NPC pages (`extended_char_*`) have no game-data
    handbook and no relation bake. v1 collapsed both into one synthetic
    `no_relation_bake_for_npc`; v2 surfaces them as separate
    `no_handbook` + `no_relations_bake` infos so the report explains
    *why* the verdict context is thinner. Without this granularity the
    `<相关角色>` block would flood as `bake_missing`."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act1", "X", [("ch01", "x")])
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    wiki_text = """<ID>extended_char_te_lei_xi_ya</ID>
<名称>特蕾西娅</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>
凯尔希：医生。
阿米娅：传承人。
博士：旧友。
</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>无</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/extended_char_te_lei_xi_ya.txt"), wiki_text)
    findings = pass_relation_navigation(wiki, kb)
    codes = {f.code for f in findings}
    assert codes == {"no_handbook", "no_relations_bake"}
    assert all(f.severity == "info" for f in findings)
    # `<相关角色>` flooding is still prevented — no per-name bake_missing.
    assert "bake_missing" not in codes


def test_pass_relation_navigation_reverse_direction_drops_self_edge(tmp_path: Path) -> None:
    """P1-4: a relation row whose `tail` is the page char must use the
    `head` display name as the other endpoint — not `tail_name` (which
    is the page's own name). The earlier code surfaced the page char as
    `page_missing` against itself."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act1", "X", [("ch01", "x")])
    _write_char(kb_root, "char_002_amiya", "阿米娅", {}, card=None)
    _write_char(kb_root, "char_003_kalts", "凯尔希", {}, card=None)
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    # Inject a reverse-direction relation row: amiya's name is mentioned
    # as tail_name on a row whose head is kalts and tail is amiya. From
    # amiya's perspective the edge is to kalts, not amiya.
    kb.relations = [{
        "head": "char_003_kalts",
        "type": "mentor",
        "tail": "char_002_amiya",
        "tail_name": "阿米娅",
        "notes": "",
    }]
    wiki_text = """<ID>char_002_amiya</ID>
<名称>阿米娅</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>
凯尔希：医生。
</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>无</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_002_amiya.txt"), wiki_text)
    findings = pass_relation_navigation(wiki, kb)
    # Should NOT flag amiya as a missing edge on amiya's own page.
    missing = {f.detail.get("name") for f in findings}
    assert "阿米娅" not in missing


def test_pass_relation_navigation_skips_non_char_tails(tmp_path: Path) -> None:
    """Bake rows can point to entity-layer tails (`ent_*` for factions /
    titles / groups like `整合运动`, `雪怪小队`, `魔王`). The wiki's
    `<相关角色>` section is for *characters*, so flagging missing factions
    as `page_missing` was producing noise findings the curator can't
    act on. Only `char_*` (playable operator) tails should drive
    page_missing."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act1", "X", [("ch01", "x")])
    _write_char(kb_root, "char_002_amiya", "阿米娅", {}, card=None)
    _write_char(kb_root, "char_003_kalts", "凯尔希", {}, card=None)
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    # Mix one playable-operator tail with two entity-layer tails (one
    # faction, one title). The faction + title should NOT drive
    # page_missing; the operator should.
    kb.relations = [
        {"head": "char_002_amiya", "type": "ally_of",
         "tail": "char_003_kalts", "tail_name": "凯尔希", "notes": ""},
        {"head": "char_002_amiya", "type": "rival_of",
         "tail": "ent_9d8a40", "tail_name": "整合运动", "notes": ""},
        {"head": "char_002_amiya", "type": "identifies_as",
         "tail": "ent_xxxxxx", "tail_name": "魔王", "notes": ""},
    ]
    wiki_text = """<ID>char_002_amiya</ID>
<名称>阿米娅</名称>
<其他名称>无</其他名称>
<简要介绍>S</简要介绍>
<相关角色>无</相关角色>
<详细介绍>D</详细介绍>
<剧情高光>1. A</剧情高光>
<战斗表现>C</战斗表现>
<相关活动>无</相关活动>
<trivia>1. T</trivia>
<角色点评>P</角色点评>"""
    wiki = parse_wiki(Path("/x/char_002_amiya.txt"), wiki_text)
    findings = pass_relation_navigation(wiki, kb)
    missing = {f.detail.get("name") for f in findings if f.code == "page_missing"}
    assert "整合运动" not in missing
    assert "魔王" not in missing
    assert "凯尔希" in missing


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


# --- story-wiki parsing + passes -------------------------------------


SAMPLE_STORY_WIKI = """<time>2026-01-01</time>
<version>v0</version>
<活动名称>测试事件</活动名称>
<ID>act_test</ID>

<剧情总结>
玉田和小猫在测试酒吧讨论了走私案。
</剧情总结>

<剧情高光>
1. **酒吧对话**：玉田直接质问。
> "你不会没看出来。" (出自：act_test/00)

2. **追逐战**：小猫凭借身手率先抵达。
</剧情高光>

<trivia>
1. 该事件有彩蛋。
</trivia>

<关键人物>
玉田：本事件主角之一。
小猫：本事件另一主角。
</关键人物>

<角色剧情概括>
玉田：在事件中坚持立场。
小猫：在事件中完成调查。
</角色剧情概括>
"""


def test_parse_story_wiki_extracts_tags() -> None:
    story = audit_wiki.parse_story_wiki(Path("/x/act_test.txt"), SAMPLE_STORY_WIKI)
    assert story.event_id == "act_test"
    assert story.name == "测试事件"
    assert "玉田" in story.tags["关键人物"]
    assert "玉田" in story.haystack
    assert story.bulleted["关键人物"]


def test_pass_story_tags_flags_missing() -> None:
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"),
        # No 剧情总结 / 剧情高光 — should flag both as missing.
        "<version>v0</version>\n<活动名称>X</活动名称>\n<ID>act_x</ID>",
    )
    findings = audit_wiki.pass_story_tags(story)
    codes = {(f.code, f.detail.get("tag")) for f in findings}
    assert ("missing_tag", "剧情总结") in codes
    assert ("missing_tag", "剧情高光") in codes


def test_pass_story_tags_clean_wiki_produces_none() -> None:
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"), SAMPLE_STORY_WIKI,
    )
    assert audit_wiki.pass_story_tags(story) == []


def test_pass_story_event_unknown_id_flags(tmp_path: Path) -> None:
    _write_indexes(tmp_path / "kb")
    kb = query.load_kb(tmp_path / "kb")
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_ghost.txt"),
        "<version>v0</version>\n<活动名称>X</活动名称>\n<ID>act_ghost</ID>",
    )
    findings = audit_wiki.pass_story_event(story, kb)
    assert any(f.code == "unknown_event_id" for f in findings)


def test_pass_story_event_missing_id_flags(tmp_path: Path) -> None:
    _write_indexes(tmp_path / "kb")
    kb = query.load_kb(tmp_path / "kb")
    story = audit_wiki.parse_story_wiki(
        Path("/x/no_id.txt"),
        "<version>v0</version>\n<活动名称>X</活动名称>",
    )
    findings = audit_wiki.pass_story_event(story, kb)
    assert any(f.code == "missing_event_id" for f in findings)


def test_pass_story_event_known_id_passes(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act_test", "测试事件",
                 [("s0", "玉田: hi\n小猫: hello\n")])
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"), SAMPLE_STORY_WIKI,
    )
    assert audit_wiki.pass_story_event(story, kb) == []


def test_pass_story_omission_flags_unmentioned_speaker(tmp_path: Path) -> None:
    """A char who speaks ≥10 lines in the event's stages but whose
    name never appears in the page haystack must surface as warn."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act_test", "测试事件",
                 [("s0", "白雪: ...\n" * 12 + "玉田: y\n")])
    _write_char(kb_root, "char_118_yuki", "白雪", sections={})
    _write_char(kb_root, "char_yutian", "玉田", sections={})
    _write_indexes(
        kb_root,
        participant={
            "char_118_yuki": [{
                "event_id": "act_test", "stage_idx": 0,
                "tier": "speaker", "spoke_lines": 12,
                "source": "participant",
                "matched_aliases": ["白雪"],
            }],
            "char_yutian": [{
                "event_id": "act_test", "stage_idx": 0,
                "tier": "speaker", "spoke_lines": 1,
                "source": "participant",
                "matched_aliases": ["玉田"],
            }],
        },
        event_to_chars={"act_test": [
            {"char_id": "char_118_yuki", "stage_idx": 0,
             "tier": "speaker", "spoke_lines": 12,
             "source": "participant",
             "matched_aliases": ["白雪"]},
            {"char_id": "char_yutian", "stage_idx": 0,
             "tier": "speaker", "spoke_lines": 1,
             "source": "participant",
             "matched_aliases": ["玉田"]},
        ]},
    )
    kb = query.load_kb(kb_root)
    # The sample story page names 玉田 + 小猫, NOT 白雪 — so 白雪 should
    # surface as an omission.
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"), SAMPLE_STORY_WIKI,
    )
    findings = audit_wiki.pass_story_omission(story, kb)
    codes = {(f.code, f.detail.get("missing_char")) for f in findings}
    assert ("page_omits_event_speaker", "char_118_yuki") in codes
    # 玉田 is named on the page AND only has 1 line — must NOT flag.
    assert ("page_omits_event_speaker", "char_yutian") not in codes


def test_pass_story_omission_suppresses_mentioned(tmp_path: Path) -> None:
    """A speaker the page DOES name (under any alias) must not flag."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act_test", "测试事件", [("s0", "X")])
    _write_char(kb_root, "char_yutian", "玉田", sections={},
                aliases=["玉田", "Yutian"])
    _write_indexes(
        kb_root,
        participant={
            "char_yutian": [{
                "event_id": "act_test", "stage_idx": 0,
                "tier": "speaker", "spoke_lines": 30,
                "source": "participant",
                "matched_aliases": ["玉田"],
            }],
        },
        event_to_chars={"act_test": [
            {"char_id": "char_yutian", "stage_idx": 0,
             "tier": "speaker", "spoke_lines": 30,
             "source": "participant",
             "matched_aliases": ["玉田"]},
        ]},
    )
    kb = query.load_kb(kb_root)
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"), SAMPLE_STORY_WIKI,
    )
    findings = audit_wiki.pass_story_omission(story, kb)
    assert findings == []


def test_all_story_claims_extracts_high_light_only() -> None:
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"), SAMPLE_STORY_WIKI,
    )
    claims = audit_wiki.all_story_claims(story)
    # The sample has 2 numbered claims in 剧情高光; 1 in trivia.
    # `all_story_claims` only pulls 剧情高光.
    sections = {c.section for c in claims}
    assert sections == {"剧情高光"}
    assert len(claims) == 2
    assert claims[0].idx == 1


def test_render_story_report_round_trip(tmp_path: Path) -> None:
    story = audit_wiki.parse_story_wiki(
        Path("/x/act_test.txt"), SAMPLE_STORY_WIKI,
    )
    findings = [Finding(
        pass_name="story_omission", severity="warn",
        code="page_omits_event_speaker", message="X",
        detail={"missing_char": "char_x", "event_id": "act_test"},
    )]
    claim = ParsedClaim(
        section="剧情高光", idx=1, title="T", prose="P",
        citation="（出自：act_test/00）",
    )
    md = audit_wiki.render_story_report(
        story, findings,
        [{"claim": claim, "verdict": {
            "verdict": "有依据", "evidence_quote": "Q",
            "quote_in_pack": True,
            "grounding_cite": {
                "kind": "event_stage", "event_id": "act_test",
                "stage_idx": 0, "line_no": 5, "line_text": "Q",
            },
            "note": "N", "parse_warnings": [],
        }}],
        timestamp="2026-05-17T12:00", backend="cli", model="gemini-3-flash",
    )
    assert "act_test" in md
    assert "活动名称: 测试事件" in md
    assert "story_omission" in md
    assert "有依据" in md
    assert "event:act_test:stage:00:line 5" in md

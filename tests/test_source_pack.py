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


def test_anchored_citation_pulls_event_companions(tmp_path: Path) -> None:
    """P0a: when a citation anchors to `(event, stage_X)` but the
    claim references content beyond stage_X, the source-pack should
    also pull the top-K overlap-ranked sibling stages from the SAME
    event. Real case: 银灰 剧情高光/7 cites 雪山降临1101/降临
    (stage_idx 23) yet the "最关键的还是'人'" line is in stage 10."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act46side", "雪山降临1101", [
        ("00 序", "雪原的远景。无关情节。"),
        ("01 锏", "锏调查天灾的征兆，无相关台词。"),
        ("10 关键", "银灰说：最关键的，永远还是'人'。"),
        ("20 临战", "战前对话，与本测试无关。"),
        ("23 降临", "圣女恩雅在圣山之巅展现神迹。"),
    ])
    _write_char(kb_root, "char_172_svrash", "银灰", {"profile": "x"})
    _write_indexes(kb_root, alias_to_char_ids={"银灰": ["char_172_svrash"]})
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="银灰强调最关键的还是人",
        char_id="char_172_svrash",
        citation="（出自：《雪山降临1101 - 23 降临》）",
        max_stages=3,
    )
    selected = {(s.event_id, s.stage_idx): s for s in pack.candidate_stages}
    # anchored stage 4 (idx for the "23 降临" stage) is always taken
    assert ("act46side", 4) in selected
    anchored_stage = selected[("act46side", 4)]
    assert "citation_anchored" in anchored_stage.selected_via
    # The high-overlap companion stage 2 ("最关键的，永远还是'人'") must
    # also land — that's the whole point of P0a.
    assert ("act46side", 2) in selected
    companion = selected[("act46side", 2)]
    assert "citation_event_companion" in companion.selected_via
    assert companion.overlap_score > 0


def test_event_companions_skip_zero_overlap(tmp_path: Path) -> None:
    """Companions with zero literal overlap are skipped — they're just
    unrelated siblings of the anchored stage. Otherwise an anchored
    cite would always crowd the pack with N-1 noise stages and leave
    no budget for safe_appearances grounding."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "actX", "样本活动", [
        ("ch00", "陈：今天天气不错。"),  # anchored
        ("ch01", "完全无关的描述段落。"),
        ("ch02", "另一段与claim毫不相关的文本。"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(kb_root, alias_to_char_ids={"陈": ["char_010_chen"]})
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="陈谈论天气",
        char_id="char_010_chen",
        citation="（出自：样本活动/ch00）",
        max_stages=3,
    )
    selected_via = {(s.event_id, s.stage_idx): s.selected_via for s in pack.candidate_stages}
    # The anchored stage must be there.
    assert ("actX", 0) in selected_via
    # The zero-overlap companions must NOT have been pulled in.
    for key in (("actX", 1), ("actX", 2)):
        if key in selected_via:
            assert "citation_event_companion" not in selected_via[key]


def test_event_companions_capped_at_remaining_budget(tmp_path: Path) -> None:
    """With `max_stages=2` and one anchored stage, exactly one companion
    can land — the remaining budget after the anchor."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "actY", "示例活动", [
        ("00", "陈：开场白。"),
        ("01", "陈：高分相关台词。陈讨论了天喟之剑的本质与剑意。"),
        ("02", "陈：另一句相关台词，也包含天喟之剑的描写。"),
        ("03", "陈：第三句相关台词，包含天喟之剑与剑意的描写。"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(kb_root, alias_to_char_ids={"陈": ["char_010_chen"]})
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="陈论及天喟之剑的剑意",
        char_id="char_010_chen",
        citation="（出自：示例活动/00）",
        max_stages=2,
    )
    keys = [(s.event_id, s.stage_idx) for s in pack.candidate_stages]
    assert len(keys) == 2
    assert ("actY", 0) in keys  # anchored
    # Exactly ONE companion from {1, 2, 3} should have landed.
    companion_keys = [k for k in keys if k != ("actY", 0)]
    assert len(companion_keys) == 1
    assert companion_keys[0][0] == "actY"
    assert companion_keys[0][1] in (1, 2, 3)


def test_rare_phrase_bonus_lifts_unique_match_stage(tmp_path: Path) -> None:
    """A 4+-char CJK substring of the claim that appears in only ONE
    stage of the candidate pool boosts that stage above a stage with
    higher broad-token overlap. Without the rare-phrase signal the
    broader stage wins on raw 3-gram count even though its match is
    incidental; with it, the specific-phrase stage lands."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "actZ", "ranker样本", [
        ("00 anchor", "陈：锚定。"),
        # ch01: broad overlap via repeated 3-gram 陈强调; no claim 4-gram
        # match (run "陈强调陈强调陈强调..." 4-grams are 陈强调陈/强调陈强/
        # 调陈强调 — none present in the claim).
        ("01 broad",
         "陈强调陈强调陈强调陈强调陈强调陈强调陈强调陈强调陈强调陈强调"),
        # ch02: rare-phrase target — the four 4-grams 最关键的/关键的还/
        # 键的还是/的还是人 are unique to this stage in the pool.
        ("02 rare", "陈：最关键的还是人"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(kb_root, alias_to_char_ids={"陈": ["char_010_chen"]})
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="陈强调最关键的还是人",
        char_id="char_010_chen",
        citation="（出自：ranker样本/00 anchor）",
        max_stages=2,
    )
    keys = [(s.event_id, s.stage_idx) for s in pack.candidate_stages]
    # anchored ch00 always lands
    assert ("actZ", 0) in keys
    # With rare-phrase bonus, ch02 (rare 4-gram match) takes the single
    # remaining companion slot over ch01 (much higher broad-token
    # overlap but zero unique-4-gram match).
    assert ("actZ", 2) in keys
    assert ("actZ", 1) not in keys


def test_chunk_max_lifts_specific_fact_stage(tmp_path: Path) -> None:
    """A multi-sentence claim is split into chunks at hard sentence
    terminators and `_score_pool` ranks by max single-chunk overlap. A
    stage that strongly grounds ONE fact (high single-chunk overlap)
    beats a stage that weakly mentions all facts (higher total
    overlap) — the failure mode multi-fact prose paragraphs hit when
    citation guidance is absent."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "actC", "chunk样本", [
        # Anchored short stage so we have 1 companion slot to fight over.
        ("00 anchor", "陈：锚定。"),
        # ch01: broad-but-shallow. Hits every claim chunk with one
        # 3-gram each, twice → total=6, max_chunk=2.
        # Claim chunks are 3-char runs only so no 4-gram rare bonus
        # interferes — both companions land at rare=0.
        ("01 broad",
         "陈强调，她公式，陈会议，陈强调，她公式，陈会议"),
        # ch02: focused on one fact. Hits chunk 1 four times →
        # total=4 (lower than ch01), max_chunk=4 (higher).
        ("02 focused",
         "陈强调，陈强调，陈强调，陈强调"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(kb_root, alias_to_char_ids={"陈": ["char_010_chen"]})
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="陈强调。她公式。陈会议。",
        char_id="char_010_chen",
        citation="（出自：chunk样本/00 anchor）",
        max_stages=2,
    )
    keys = [(s.event_id, s.stage_idx) for s in pack.candidate_stages]
    assert ("actC", 0) in keys  # anchored
    # Before R5b the broad stage would have won on whole-overlap (6 > 4);
    # with chunk-max ranking the focused stage wins (max_chunk 4 > 2).
    assert ("actC", 2) in keys
    assert ("actC", 1) not in keys


def test_single_sentence_claim_skips_chunk_ranking(tmp_path: Path) -> None:
    """A single-sentence claim produces no chunks (chunk-pattern tuple
    is empty), so the ranker falls back to legacy whole-overlap
    ordering — no behaviour change for short claims. The broad stage
    wins because there's no max-chunk signal to lift the focused
    stage."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "actS", "single样本", [
        ("00 anchor", "陈：锚定。"),
        ("01 broad",
         "陈强调，她公式，陈会议，陈强调，她公式，陈会议"),
        ("02 focused",
         "陈强调，陈强调，陈强调，陈强调"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(kb_root, alias_to_char_ids={"陈": ["char_010_chen"]})
    kb = query.load_kb(kb_root)
    # Single-sentence claim — no trailing 。 and no internal split point.
    pack = build_source_pack(
        kb,
        claim="陈强调她公式陈会议",
        char_id="char_010_chen",
        citation="（出自：single样本/00 anchor）",
        max_stages=2,
    )
    keys = [(s.event_id, s.stage_idx) for s in pack.candidate_stages]
    assert ("actS", 0) in keys
    # Whole-overlap winner (ch01) takes the slot when chunking is off.
    assert ("actS", 1) in keys


def test_max_stages_caps_output(chen_kb: query.KB) -> None:
    pack = build_source_pack(
        chen_kb,
        claim="陈",
        char_id="char_010_chen",
        max_stages=1,
    )
    assert len(pack.candidate_stages) == 1
    assert pack.budget["stages_emitted"] == 1


def test_citationless_claim_broadens_pool_to_named_appearances(tmp_path: Path) -> None:
    """When no citation guidance resolves, the safe-appearances pool
    widens to include `participant tier=named` rows so the audit can
    reach events where the char is mentioned but isn't a recorded
    speaker — needed for multi-fact prose paragraphs (no citation) that
    name events whose canonical speaker alias differs from the char's
    display name. The cited path is unchanged: the broaden annotation
    only fires when citation_stages is empty."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "actName", "命名样本", [
        ("ch00", "陈在场景中只被叙述提到一次。其它内容与claim相关。陈讨论流程。"),
    ])
    _write_char(kb_root, "char_010_chen", "陈", {"profile": "x"})
    _write_indexes(
        kb_root,
        participant={
            "char_010_chen": [
                {"event_id": "actName", "stage_idx": 0, "source": "participant",
                 "tier": "named", "spoke_lines": 0, "mention_count": 2,
                 "matched_aliases": ["陈某"], "story_set_name": None},
            ],
        },
        event_to_chars={
            "actName": [
                {"char_id": "char_010_chen", "stage_idx": 0, "source": "participant",
                 "tier": "named", "spoke_lines": 0, "mention_count": 2,
                 "matched_aliases": ["陈某"], "story_set_name": None},
            ],
        },
        alias_to_char_ids={"陈": ["char_010_chen"], "陈某": ["char_010_chen"]},
    )
    kb = query.load_kb(kb_root)
    pack = build_source_pack(
        kb,
        claim="陈讨论流程",
        char_id="char_010_chen",
    )
    selected_via = {(s.event_id, s.stage_idx): s.selected_via
                    for s in pack.candidate_stages}
    assert ("actName", 0) in selected_via
    tags = selected_via[("actName", 0)]
    assert "safe_appearances" in tags
    assert "narration_broadened" in tags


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
    kb_root.mkdir(parents=True, exist_ok=True)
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
    # Operator path: entity envelope mirrors char_id.
    assert reloaded["entity_id"] == "char_010_chen"
    assert reloaded["entity_type"] == "operator"


# --- non-operator entity path (tier B/C/D) --------------------------


def _kb_with_entity(
    tmp_path: Path,
    *,
    entity: dict,
    entity_summary: dict,
    events: list[tuple[str, str, list[tuple[str, str]]]],
    curated_sections: dict[str, str] | None = None,
) -> query.KB:
    """Build a tiny KB with one non-operator entity in entities.jsonl,
    a few events, an entity_to_events_summary index, and optionally
    some curated dossier sections under kb/curated/chars/<entity_id>/.
    """
    kb_root = tmp_path / "kb"
    for ev_id, ev_name, stages in events:
        _write_event(kb_root, ev_id, ev_name, stages)
    _write_indexes(kb_root)
    # Tier-C/D entity row + entity_to_events_summary index.
    paths.entities_jsonl_path(kb_root).write_text(
        json.dumps(entity, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    idx_dir = paths.indexes_root(kb_root)
    (idx_dir / "entity_to_events_summary.json").write_text(
        json.dumps(entity_summary, ensure_ascii=False), encoding="utf-8"
    )
    # Curated dossier sections at kb/curated/chars/<entity_id>/.
    if curated_sections:
        curated_root = tmp_path / "curated"
        ent_dir = curated_root / "chars" / entity["id"]
        ent_dir.mkdir(parents=True, exist_ok=True)
        for sec, body in curated_sections.items():
            (ent_dir / f"{sec}.md").write_text(body, encoding="utf-8")
        # `get_entity_section` defaults to `default_curated_root()` which is
        # `cwd / kb/curated`. The test changes cwd to make that resolve.
        # Simpler: pass curated_root explicitly in the test via
        # paths.default_curated_root being monkeypatched, but the simplest
        # is to write under the cwd-relative path the helper uses.
    return query.load_kb(kb_root)


def test_non_operator_pack_basic_appearances(tmp_path: Path) -> None:
    """A tier-C wiki-only NPC with two stage appearances. The pack
    should carry entity_id + entity_type + entity_appearances + at
    least one candidate_stage scored against the claim. Handbook /
    card / relation_hints stay empty (no game-data dossier exists)."""
    entity = {
        "id": "ent_dab856",
        "name": "作家",
        "entity_type": "npc",
        "char_id": None,
        "appellation": None,
        "aliases": ["作家", "歌唱家", "extended_char_zuo_jia"],
        "sources": ["auto_from_wiki"],
        "wiki_stem": "extended_char_zuo_jia",
    }
    entity_summary = {
        "ent_dab856": [
            {"event_id": "act31side", "stage_idx": 0, "source": "summary",
             "tier": "named", "matched_aliases": ["作家"]},
            {"event_id": "act99side", "stage_idx": 0, "source": "summary",
             "tier": "named", "matched_aliases": ["歌唱家"]},
        ],
    }
    kb = _kb_with_entity(
        tmp_path,
        entity=entity,
        entity_summary=entity_summary,
        events=[
            ("act31side", "苦难摇篮", [
                ("ch01", "作家在酒馆里讲述塔拉的故事，听众围坐。"),
                ("ch02", "不相关的剧情段落。"),
            ]),
            ("act99side", "多索雷斯假日", [
                ("ch01", "无关章节，与作家无关。"),
            ]),
        ],
    )
    pack = build_source_pack(
        kb, claim="作家讲述塔拉的故事", entity_id="ent_dab856"
    )
    # Envelope tells the caller this is a tier-C path.
    assert pack.entity_id == "ent_dab856"
    assert pack.entity_type == "npc"
    assert pack.entity_name == "作家"
    assert pack.char_id is None
    # Tier C is auto_from_wiki — must be flagged navigation_only so the
    # audit harness doesn't treat the entity itself as evidence.
    assert pack.entity_sources == ("auto_from_wiki",)
    assert pack.entity_navigation_only is True
    # Operator-only fields are empty for non-operators by design.
    assert pack.handbook == ()
    assert pack.card is None
    assert pack.relation_hints == ()
    # Appearances are surfaced for navigation (both stages).
    apps = {(a.event_id, a.stage_idx) for a in pack.entity_appearances}
    assert apps == {("act31side", 0), ("act99side", 0)}
    # The overlap-relevant stage made the cut.
    assert pack.candidate_stages, "expected at least one candidate stage"
    top = pack.candidate_stages[0]
    assert top.event_id == "act31side"
    assert top.stage_idx == 0
    assert "entity_appearance" in top.selected_via


def test_non_operator_pack_missing_entity_returns_unresolved(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    kb_root.mkdir(parents=True, exist_ok=True)
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    pack = build_source_pack(kb, claim="X", entity_id="ent_ghost00")
    assert pack.entity_id == "ent_ghost00"
    assert pack.entity_type is None
    assert any(
        u.surface == "ent_ghost00" and u.reason == "missing_entity"
        for u in pack.unresolved
    )


def test_entity_id_for_operator_routes_to_char_path(chen_kb: query.KB) -> None:
    """Passing an operator's entity_id (== char_id for operators) must
    produce the same dossier as the existing char_id call. This is the
    operator-byte-identical regression check for the new dispatcher."""
    # The chen_kb fixture writes char_010_chen as an operator manifest
    # but no entities.jsonl row — so we hand-augment by attaching one.
    ent = {
        "id": "char_010_chen", "name": "陈", "entity_type": "operator",
        "char_id": "char_010_chen", "appellation": None,
        "aliases": ["陈"], "sources": ["character_table"],
    }
    paths.entities_jsonl_path(chen_kb.root).write_text(
        json.dumps(ent, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    kb = query.load_kb(chen_kb.root)
    via_char_id = build_source_pack(
        kb, claim="陈", char_id="char_010_chen",
    )
    via_entity_id = build_source_pack(
        kb, claim="陈", entity_id="char_010_chen",
    )
    # The operator-routed pack should be functionally identical.
    assert via_entity_id.char_id == via_char_id.char_id == "char_010_chen"
    assert via_entity_id.entity_id == "char_010_chen"
    assert via_entity_id.entity_type == "operator"
    assert len(via_entity_id.handbook) == len(via_char_id.handbook)
    # Operators are evidence-quality — must NOT be flagged navigation_only.
    assert via_entity_id.entity_navigation_only is False
    assert via_char_id.entity_navigation_only is False
    assert "character_table" in via_entity_id.entity_sources


def test_tier_d_unknown_entity_is_navigation_only(tmp_path: Path) -> None:
    """A tier-D auto-seeded unknown (sourced from `<关键人物>` summary
    extraction) must be flagged as navigation_only — its existence is
    inferred from an LLM summary, not from raw game data or curation."""
    entity = {
        "id": "ent_bbbbbb",
        "name": "预言家",
        "entity_type": "unknown",
        "char_id": None,
        "appellation": None,
        "aliases": ["预言家"],
        "sources": ["kb/summaries:<关键人物>"],
    }
    entity_summary = {
        "ent_bbbbbb": [
            {"event_id": "act31side", "stage_idx": None, "source": "summary",
             "tier": "named", "matched_aliases": ["预言家"]},
        ],
    }
    kb = _kb_with_entity(
        tmp_path,
        entity=entity,
        entity_summary=entity_summary,
        events=[("act31side", "测试事件", [("ch01", "无关。")])],
    )
    pack = build_source_pack(kb, claim="X", entity_id="ent_bbbbbb")
    assert pack.entity_type == "unknown"
    assert pack.entity_navigation_only is True
    assert "kb/summaries:<关键人物>" in pack.entity_sources


def test_curated_entity_is_evidence_quality(tmp_path: Path) -> None:
    """A tier-B curated NPC (sourced from `entities_curated.jsonl`) is
    human-vetted and counts as evidence — navigation_only must be False."""
    entity = {
        "id": "ent_cccccc",
        "name": "测试NPC",
        "entity_type": "npc",
        "char_id": None,
        "appellation": None,
        "aliases": ["测试NPC"],
        "sources": ["entities_curated.jsonl"],
    }
    kb = _kb_with_entity(
        tmp_path,
        entity=entity,
        entity_summary={"ent_cccccc": []},
        events=[],
    )
    pack = build_source_pack(kb, claim="X", entity_id="ent_cccccc")
    assert pack.entity_navigation_only is False


def test_non_operator_pack_round_trips_to_json(tmp_path: Path) -> None:
    entity = {
        "id": "ent_aaaaaa",
        "name": "测试NPC",
        "entity_type": "npc",
        "char_id": None,
        "appellation": None,
        "aliases": ["测试NPC"],
        "sources": ["auto_from_wiki"],
    }
    entity_summary = {
        "ent_aaaaaa": [
            {"event_id": "act31side", "stage_idx": 0, "source": "summary",
             "tier": "named", "matched_aliases": ["测试NPC"]},
        ],
    }
    kb = _kb_with_entity(
        tmp_path,
        entity=entity,
        entity_summary=entity_summary,
        events=[("act31side", "测试事件", [
            ("ch01", "测试NPC出现在剧情中。"),
        ])],
    )
    pack = build_source_pack(kb, claim="测试", entity_id="ent_aaaaaa")
    blob = source_pack.to_json_dict(pack)
    s = json.dumps(blob, ensure_ascii=False)
    reloaded = json.loads(s)
    assert reloaded["entity_id"] == "ent_aaaaaa"
    assert reloaded["entity_type"] == "npc"
    assert len(reloaded["entity_appearances"]) == 1
    # Round-trip back to dataclasses.
    pack2 = source_pack.from_json_dict(reloaded)
    assert pack2.entity_id == "ent_aaaaaa"
    assert len(pack2.entity_appearances) == 1
    assert pack2.entity_appearances[0].event_id == "act31side"


# --- event-anchored pack (story audit) -------------------------------


def test_event_anchored_pack_ranks_stages_by_overlap(tmp_path: Path) -> None:
    """A story-anchored pack pulls every stage of the event, ranks
    them against the claim by literal-overlap, and returns the top
    --max-stages chunks. No char/entity context is set."""
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act_story", "测试事件", [
        ("intro", "无关引子。\n"),
        ("middle", "玉田在酒吧里讨论走私案。玉田与小猫对话。\n"),
        ("finale", "结尾段落，几乎没有玉田。\n"),
    ])
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)

    pack = build_source_pack(
        kb,
        claim="玉田在酒吧讨论走私",
        event_id="act_story",
        max_stages=2,
    )
    # Envelope: event-anchored, char/entity fields empty.
    assert pack.event_id == "act_story"
    assert pack.event_name == "测试事件"
    assert pack.char_id is None
    assert pack.entity_id is None
    assert pack.handbook == ()
    assert pack.card is None
    # Ranking: middle stage (highest overlap) must be top.
    assert pack.candidate_stages
    top = pack.candidate_stages[0]
    assert top.stage_idx == 1  # the middle stage
    assert "玉田" in top.text
    # selected_via marks event-anchored stages so the auditor can tell.
    assert "event_stage" in top.selected_via


def test_event_anchored_pack_missing_event_returns_unresolved(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    pack = build_source_pack(kb, claim="X", event_id="act_ghost")
    assert pack.event_id == "act_ghost"
    assert pack.event_name is None
    assert pack.candidate_stages == ()
    assert any(
        u.surface == "act_ghost" and u.reason == "missing_event"
        for u in pack.unresolved
    )


def test_event_anchored_pack_round_trips_to_json(tmp_path: Path) -> None:
    kb_root = tmp_path / "kb"
    _write_event(kb_root, "act_story", "测试事件",
                 [("s0", "玉田\n小猫\n")])
    _write_indexes(kb_root)
    kb = query.load_kb(kb_root)
    pack = build_source_pack(kb, claim="玉田", event_id="act_story")
    blob = source_pack.to_json_dict(pack)
    reloaded = source_pack.from_json_dict(json.loads(json.dumps(blob, ensure_ascii=False)))
    assert reloaded.event_id == "act_story"
    assert reloaded.event_name == "测试事件"
    assert reloaded.char_id is None


def test_char_anchor_takes_priority_over_event_anchor(chen_kb: query.KB) -> None:
    """If both char_id and event_id are passed (rare; defensive), the
    char path wins so existing flows stay byte-identical."""
    pack = build_source_pack(
        chen_kb, claim="陈",
        char_id="char_010_chen",
        event_id="act_anything",
    )
    assert pack.char_id == "char_010_chen"
    # No event anchor leaked into the envelope.
    assert pack.event_id is None

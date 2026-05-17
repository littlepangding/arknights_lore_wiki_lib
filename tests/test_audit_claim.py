"""Tests for `libs.kb.audit_claim`.

The LLM call is stubbed via the `query_fn` parameter on `audit_claim`,
so no network / process call happens. Coverage:

  - prompt embeds the pack's stages + handbook with section markers
  - `parse_response` reads `<判断>` / `<证据>` / `<说明>` and normalizes
    verdict-word drift (`有依据` vs `有` vs `支持`)
  - `quote_in_pack` is True iff the LLM's evidence quote appears in
    *some* pack text body (stage or handbook)
  - `grounding_cite` points at the right chunk + line_no
  - the `quote_not_in_pack` warning surfaces when the LLM hallucinates
  - the `malformed_verdict` warning surfaces when the verdict word
    didn't normalize
  - the `audit_claim` top-level dispatcher honors the `query_fn`
    injection (and never calls the real LLM in tests)
"""

from __future__ import annotations

from dataclasses import replace as dc_replace
from pathlib import Path

import pytest

from libs.kb import audit_claim, source_pack


# --- minimal pack builder (no KB required) ---------------------------


def _make_pack(
    *,
    claim: str = "陈与林雨霞共骑一辆自行车在巷道中飞驰",
    char_id: str | None = "char_010_chen",
    char_name: str | None = "陈",
    stages: list[tuple[str, int, str | None, str]] = (),
    handbook: list[tuple[str, str, str, str]] = (),
    claimed_source: str | None = None,
) -> source_pack.SourcePack:
    """Hand-roll a SourcePack — sidesteps the full build pipeline so
    these tests stay focused on the verdict logic."""
    stage_refs = tuple(
        source_pack.StageRef(
            event_id=eid,
            event_name=None,
            stage_idx=sidx,
            stage_name=sname,
            avg_tag=None,
            text=text,
            line_count=text.count("\n") + (1 if text and not text.endswith("\n") else 0),
            char_count=len(text),
            truncated=False,
            selected_via=("test",),
            overlap_score=0,
        )
        for (eid, sidx, sname, text) in stages
    )
    handbook_refs = tuple(
        source_pack.HandbookSection(
            char_id=cid,
            char_name=cname,
            section=sec,
            text=body,
            line_count=body.count("\n") + (1 if body and not body.endswith("\n") else 0),
            char_count=len(body),
        )
        for (cid, cname, sec, body) in handbook
    )
    parsed = (
        source_pack.ClaimedSourceParse(raw=claimed_source, hints=())
        if claimed_source else None
    )
    return source_pack.SourcePack(
        claim=claim,
        char_id=char_id,
        char_name=char_name,
        char_aliases=(),
        char_family=(char_id,) if char_id else (),
        claimed_source=parsed,
        candidate_stages=stage_refs,
        handbook=handbook_refs,
        card=None,
        relation_hints=(),
        unresolved=(),
        warnings=(),
        budget={"max_stages": 3, "max_stage_chars": 8000,
                "stages_emitted": len(stage_refs),
                "stage_chars_emitted": sum(s.char_count for s in stage_refs),
                "handbook_chars_emitted": sum(h.char_count for h in handbook_refs)},
    )


# --- prompt construction -----------------------------------------


def test_prompt_embeds_stage_and_handbook_markers() -> None:
    pack = _make_pack(
        stages=[("act99side", 0, "ch01", "陈与林雨霞共骑一辆自行车")],
        handbook=[("char_010_chen", "陈", "archive", "陈出身大炎陈氏家族。")],
    )
    system, user = audit_claim.build_audit_prompt(pack)
    assert "审核员" in system
    assert pack.claim in user
    assert "event=act99side" in user
    assert "ch01" in user
    assert "干员档案:" in user and "char_010_chen" in user
    assert "archive" in user
    assert "陈出身大炎陈氏家族。" in user


def test_prompt_summarises_claimed_source(monkeypatch) -> None:
    pack = _make_pack(
        claimed_source="（出自：活动剧情/苦难摇篮）",
        stages=[("main_7", 2, "别离之夜", "陈：今天起，我们恩怨两消。")],
    )
    _, user = audit_claim.build_audit_prompt(pack)
    assert "维基声称来源" in user
    assert "苦难摇篮" in user


# --- verdict parsing --------------------------------------------


_OK_BODY = """<判断>
有依据
</判断>

<证据>
陈与林雨霞共骑一辆自行车
</证据>

<说明>
原文章节 ch01 中直接出现该描述。
</说明>"""


def test_parse_response_grounded_quote_in_stage() -> None:
    pack = _make_pack(
        stages=[("act99side", 0, "ch01", "陈与林雨霞共骑一辆自行车")],
    )
    v = audit_claim.parse_response(pack, _OK_BODY)
    assert v.verdict == "有依据"
    assert v.evidence_quote == "陈与林雨霞共骑一辆自行车"
    assert v.quote_in_pack is True
    assert v.grounding_cite is not None
    assert v.grounding_cite.kind == "event_stage"
    assert v.grounding_cite.event_id == "act99side"
    assert v.grounding_cite.line_no == 1
    assert v.parse_warnings == ()


def test_parse_response_grounded_in_handbook() -> None:
    pack = _make_pack(
        handbook=[("char_1050_chen3", "赤刃明霄陈", "archive",
                   "她仅凭书刀便令整座玉门瞬间断电。")],
    )
    body = _OK_BODY.replace("陈与林雨霞共骑一辆自行车", "她仅凭书刀便令整座玉门瞬间断电")
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "有依据"
    assert v.quote_in_pack is True
    assert v.grounding_cite is not None
    assert v.grounding_cite.kind == "char_section"
    assert v.grounding_cite.char_id == "char_1050_chen3"
    assert v.grounding_cite.section == "archive"


def test_parse_response_quote_not_in_pack_flags() -> None:
    """The LLM 'cited' a line that isn't anywhere in the pack —
    quote_in_pack=False + a parse_warning so the auditor flags it."""
    pack = _make_pack(
        stages=[("act99side", 0, "ch01", "陈与林雨霞共骑一辆自行车")],
    )
    bad_body = _OK_BODY.replace(
        "陈与林雨霞共骑一辆自行车",
        "陈使用了从未出现过的招式叫做天罗剑阵",  # not in pack
    )
    v = audit_claim.parse_response(pack, bad_body)
    assert v.evidence_quote == "陈使用了从未出现过的招式叫做天罗剑阵"
    assert v.quote_in_pack is False
    assert v.grounding_cite is None
    assert "quote_not_in_pack" in v.parse_warnings


def test_parse_response_无证据_no_quote() -> None:
    pack = _make_pack(stages=[("act99side", 0, "ch01", "x")])
    body = """<判断>
无依据
</判断>

<证据>
无
</证据>

<说明>
片段中没有相关描述。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "无依据"
    assert v.evidence_quote is None
    assert v.quote_in_pack is False
    assert v.grounding_cite is None
    assert v.parse_warnings == ()


def test_parse_response_verdict_word_normalization() -> None:
    pack = _make_pack()
    # LLM wrote `支持` instead of `有依据` — normalizer maps it.
    body = _OK_BODY.replace("有依据", "支持")
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "有依据"


def test_normalize_verdict_negative_phrasings() -> None:
    """The LLM frequently writes `没有依据` / `不是有依据` / `没有任何依据`
    instead of the canonical `无依据`. An earlier substring-scan
    implementation inverted these to `有依据`."""
    f = audit_claim._normalize_verdict
    assert f("没有依据") == "无依据"
    assert f("不是有依据") == "无依据"
    assert f("不具有依据") == "无依据"
    assert f("没有任何依据") == "无依据"
    assert f("这条描述并不是有依据的") == "无依据"
    assert f("片段中没有任何对此的描述，因此无依据。") == "无依据"
    assert f("未支持") == "无依据"
    # Make sure the negation guard doesn't over-trigger on positive
    # forms where the negation char is unrelated (`充` ≠ negation).
    assert f("该描述有充分依据") == "有依据"
    assert f("无法判断") == "不确定"


def test_verdict_downgrade_无依据_to_不确定_on_absence() -> None:
    """P0b: gemini-flash frequently violates the prompt rule "if the
    pack doesn't mention the topic, judge 不确定 (not 无依据)". When
    the verdict is 无依据 and the note phrases the finding as
    absence-from-pack (`未出现`, `未提及`, `无法核实`, ...) without
    any contradiction marker, route to 不确定 and emit a warning.
    Real case: cetsyr 剧情高光/5 'note: 原文片段未出现锚点表述...
    无法核实'."""
    pack = _make_pack(stages=[("main_15", 6, "ch06", "无关情节占位。")])
    body = """<判断>
无依据
</判断>

<证据>
无
</证据>

<说明>
原文片段中未出现"锚点"表述，未包含主动切断连接的行为，无法核实该描述。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "不确定"
    assert "verdict_downgraded_to_uncertain" in v.parse_warnings


def test_verdict_downgrade_skipped_on_contradiction() -> None:
    """If the note contains a contradiction marker (`事实矛盾`, `相反`,
    `明确指出`, `而非`, ...), do NOT downgrade — the LLM has caught a
    real contradiction with the pack. Real case: cqbw Scout 假死."""
    pack = _make_pack(stages=[("main_8", 32, "ch32",
        "W: 我是被迫取走了他的命。Scout 已经死了。")])
    body = """<判断>
无依据
</判断>

<证据>
W: 我是被迫取走了他的命。
</证据>

<说明>
原文明确指出Scout已死，而非描述所说的"假死"，存在事实矛盾。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "无依据"
    assert "verdict_downgraded_to_uncertain" not in v.parse_warnings


def test_verdict_downgrade_only_applies_to_无依据() -> None:
    """The downgrade gate only triggers when the verdict is 无依据.
    A 有依据 verdict whose note happens to contain absence-flavored
    phrasing (e.g. about a different sub-fact in a prose claim) must
    NOT be touched."""
    pack = _make_pack(stages=[("main_5", 5, "ch05", "陈：你来啦。")])
    body = """<判断>
有依据
</判断>

<证据>
陈：你来啦。
</证据>

<说明>
描述主体有依据；不过片段未提及次要细节A。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "有依据"
    assert "verdict_downgraded_to_uncertain" not in v.parse_warnings


def test_parse_response_malformed_verdict() -> None:
    pack = _make_pack()
    body = """<判断>
含糊不清
</判断>

<证据>
无
</证据>

<说明>
未给出明确意见。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.verdict == "malformed"
    assert "malformed_verdict" in v.parse_warnings


def test_parse_response_strips_blockquote_marker() -> None:
    """LLM quoted with a `> ` prefix — the cleaner strips it before
    matching."""
    pack = _make_pack(stages=[("a", 0, "ch1", "陈：恩怨两消。")])
    body = _OK_BODY.replace(
        "陈与林雨霞共骑一辆自行车",
        "> 陈：恩怨两消。",
    )
    v = audit_claim.parse_response(pack, body)
    assert v.evidence_quote == "陈：恩怨两消。"
    assert v.quote_in_pack is True


def test_parse_response_strips_curly_quotes() -> None:
    pack = _make_pack(stages=[("a", 0, "ch1", "陈：恩怨两消。")])
    body = _OK_BODY.replace(
        "陈与林雨霞共骑一辆自行车",
        "“陈：恩怨两消。”",
    )
    v = audit_claim.parse_response(pack, body)
    assert v.evidence_quote == "陈：恩怨两消。"
    assert v.quote_in_pack is True


def test_grounding_normalises_full_width_punctuation() -> None:
    """P2-5: pack has full-width punctuation; LLM re-quotes with the
    half-width equivalent. The recheck normalises both sides so the
    quote still grounds. Plan D shu had 9/10 verdicts misfire on this
    class — see `tmp/audit/_fix_plan.md`."""
    pack = _make_pack(stages=[(
        "act99side", 0, "ch01",
        "陈说道：「我已经没必要再瞒下去了。今天起，我们恩怨两消。」",
    )])
    body = """<判断>
有依据
</判断>

<证据>
"我已经没必要再瞒下去了."
</证据>

<说明>
原文有此句。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.quote_in_pack is True
    assert "quote_not_in_pack" not in v.parse_warnings


def test_grounding_fuzzy_matches_minor_ellipsis_drift() -> None:
    """P2-5: LLM re-renders `……` as `...` and pads a space — the exact
    substring match would fail, but the fuzzy fallback locates the
    legitimate quote and grounds it."""
    pack = _make_pack(stages=[(
        "act99side", 0, "ch01",
        "他低声道：你给我看好了……死胖子，这些火不再听你的话乱来。",
    )])
    body = """<判断>
有依据
</判断>

<证据>
你给我看好了... 死胖子, 这些火不再听你的话乱来
</证据>

<说明>
原文有此句。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.quote_in_pack is True
    assert "quote_not_in_pack" not in v.parse_warnings


def test_grounding_splits_on_chinese_period() -> None:
    """The LLM frequently smushes consecutive same-speaker dialogue
    lines by dropping both the newline AND the repeated speaker
    prefix: `阿米娅:line1。line2。line3` where the source has each
    line on its own row with `阿米娅:` repeated. Without splitting on
    `。`, no single source line substring-matches the joined fragment.
    Real case: amiya's main_13/14 challenge speech."""
    pack = _make_pack(stages=[("a", 0, "ch1",
        "阿米娅:我决定向你们挑战。\n"
        "阿米娅:我会向你们挑战，以我，魔王之名。\n"
        "阿米娅:那我们为何还要生活？")])
    body = """<判断>
有依据
</判断>

<证据>
阿米娅:我决定向你们挑战。我会向你们挑战，以我，魔王之名。那我们为何还要生活？
</证据>

<说明>
三句台词均见原文。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.quote_in_pack is True
    assert v.grounding_cite is not None


def test_grounding_accepts_fragment_when_joined_form_misses() -> None:
    """The LLM commonly concatenates 2–3 non-contiguous source lines
    into one `<证据>` block. Pre-fix the joined form failed substring
    match (the source has other speaker turns between the lines) and
    the whole verdict was flagged `quote_not_in_pack`. The fix splits
    on structural delimiters (`\\n`, `；`, `……`) and accepts when any
    fragment grounds. Real case: char_017_huang's 剧情高光/4 LLM
    evidence was three separate `煌:` dialogue lines."""
    pack = _make_pack(stages=[("a", 0, "ch1",
        "煌:可这是我能在百灶找到的，为数不多的与我爸有关的东西了。\n"
        "另一个角色：嗯。\n"
        "煌:但如果说我爸的死另有蹊跷，那就完全不一样了。\n"
        "另一个角色：那你打算怎么办？\n"
        "煌:我想知道真相，因为我必须给我爸一个交代，也必须给自己一个交代。")])
    body = """<判断>
有依据
</判断>

<证据>
煌:可这是我能在百灶找到的，为数不多的与我爸有关的东西了。
煌:但如果说我爸的死另有蹊跷，那就完全不一样了。
煌:我想知道真相，因为我必须给我爸一个交代，也必须给自己一个交代。
</证据>

<说明>
三段台词均见原文。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.quote_in_pack is True
    assert v.grounding_cite is not None
    # The fragment recheck should pick one of the source lines.
    assert "煌:" in v.grounding_cite.line_text


def test_grounding_accepts_fragment_with_chinese_ellipsis() -> None:
    """LLM joins two passages with `……` for omitted text. Each side of
    the ellipsis is a real source fragment but the joined string isn't
    a contiguous substring of any body."""
    pack = _make_pack(stages=[("a", 0, "ch1",
        "我决定向你们挑战。我会向你们挑战，以我，魔王之名。\n"
        "（更多对话省略 ...）\n"
        "如果一切的结局，早就被你们借预言的口吻编订成册，那我们为何还要存在？")])
    body = """<判断>
有依据
</判断>

<证据>
我决定向你们挑战。我会向你们挑战，以我，魔王之名……如果一切的结局，早就被你们借预言的口吻编订成册，那我们为何还要存在？
</证据>

<说明>
两段台词分别在原文中。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.quote_in_pack is True
    assert v.grounding_cite is not None


def test_grounding_finds_quote_across_line_boundary() -> None:
    """Quote starts on one line and ends on another. Recheck still
    locates it (the fallback whole-body search)."""
    pack = _make_pack(stages=[("a", 0, "ch1", "他说道：\n你应该记得的是。")])
    body = """<判断>
有依据
</判断>

<证据>
你应该记得的是
</证据>

<说明>
原文有此句。
</说明>"""
    v = audit_claim.parse_response(pack, body)
    assert v.quote_in_pack is True
    assert v.grounding_cite is not None
    assert v.grounding_cite.line_no == 2


# --- audit_claim top-level (LLM injected) ----------------------


def test_audit_claim_uses_injected_query_fn() -> None:
    pack = _make_pack(stages=[("a", 0, "ch1", "陈：测试。")])
    captured = {}

    def fake_query_fn(client, system, user, required_tags):
        captured["system"] = system
        captured["user"] = user
        captured["tags"] = required_tags
        return """<判断>
有依据
</判断>

<证据>
陈：测试。
</证据>

<说明>
原文匹配。
</说明>"""

    class _FakeClient:
        default_model = "fake"

        def query(self, *a, **kw):
            raise AssertionError("real client must not be called in tests")

    v = audit_claim.audit_claim(
        pack, _FakeClient(), model="fake-1", backend_label="test",
        query_fn=fake_query_fn,
    )
    assert v.verdict == "有依据"
    assert v.quote_in_pack is True
    assert v.model == "fake-1"
    assert v.backend == "test"
    assert captured["tags"] == audit_claim.AUDIT_REQUIRED_TAGS
    assert "审核员" in captured["system"]
    assert pack.claim in captured["user"]

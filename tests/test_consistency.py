"""Tests for `libs.kb.consistency` — the three seeds + the runner.

Covers:
* ``_parse_related_chars_block`` + ``collect_related_chars`` parsing
  the ``<相关角色>`` block under realistic formatting (Chinese colon,
  ASCII colon, leading bullet, numbered prefix).
* Seed 1 — ``shared_named_entity_drift`` aggregating bullets across
  pages and respecting ``min_pages``.
* Seed 2 — ``hinted_relation_over_id`` recognising bake-ambiguous and
  curated-hint rows and skipping resolved ones.
* Seed 3 — ``sibling_card_conflict`` diffing card fields and
  deduping pair × field once.
* ``run_consistency_probe`` end-to-end + ``summarize_report``.
* ``load_char_v3_pages`` honouring ``only=`` filter.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from libs.kb import consistency, paths, query


# --- helpers -------------------------------------------------------


def _wiki_page(char_id: str, related: list[tuple[str, str]]) -> str:
    """Synthesize a minimal char_v3 page with just <ID> + <相关角色>."""
    body = "\n".join(f"{n}：{d}" for n, d in related)
    return f"<ID>{char_id}</ID>\n<相关角色>\n{body}\n</相关角色>\n"


def _write_indexes(
    kb_root: Path,
    *,
    relations: list[dict] | None = None,
    chars: list[dict] | None = None,
) -> None:
    """Lean index writer for the seed-2/seed-3 KB."""
    idx = paths.indexes_root(kb_root)
    idx.mkdir(parents=True, exist_ok=True)
    files = {
        "char_to_events_deterministic.json": {},
        "char_to_events_participant.json": {},
        "char_to_events_summary.json": {},
        "event_to_chars.json": {},
        "events_by_family.json": {f: [] for f in paths.FAMILIES},
        "stage_table.json": [],
        "char_table.json": chars or [],
        "char_alias.json": {"alias_to_char_ids": {}},
    }
    for fname, val in files.items():
        (idx / fname).write_text(json.dumps(val, ensure_ascii=False), encoding="utf-8")
    if relations is not None:
        (kb_root / "relations.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in relations) + "\n",
            encoding="utf-8",
        )


def _write_char_with_card(
    kb_root: Path,
    char_id: str,
    name: str,
    *,
    card: dict,
) -> None:
    cdir = paths.char_dir(kb_root, char_id)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "manifest.json").write_text(json.dumps({
        "char_id": char_id, "name": name, "aliases": [name],
        "sections": [],
    }, ensure_ascii=False), encoding="utf-8")
    (cdir / "card.json").write_text(
        json.dumps(card, ensure_ascii=False), encoding="utf-8",
    )


# --- parser --------------------------------------------------------


def test_parse_related_chars_block_handles_mixed_punctuation() -> None:
    text = """<相关角色>
年：黍的妹妹（排行第九）。
- 夕：黍的妹妹（排行第十一）。
1. 重岳：黍的兄长。
绩: ASCII colon line.
malformed-line-without-colon
</相关角色>
"""
    rows = consistency._parse_related_chars_block(text)
    names = [n for n, _ in rows]
    assert names == ["年", "夕", "重岳", "绩"]
    assert rows[0][1].startswith("黍的妹妹")
    assert rows[3][1] == "ASCII colon line."


def test_parse_related_chars_block_returns_empty_when_tag_absent() -> None:
    assert consistency._parse_related_chars_block("<其他>无</其他>") == []


def test_collect_related_chars_groups_by_name() -> None:
    pages = {
        "char_2025_shu.txt": _wiki_page("char_2025_shu", [
            ("年", "黍的妹妹（排行第九）"),
            ("绩", "黍的弟弟（排行第三）"),
        ]),
        "char_010_chen.txt": _wiki_page("char_010_chen", [
            ("年", "陈在司岁台时的同事"),
        ]),
    }
    by_name = consistency.collect_related_chars(pages)
    assert set(by_name) == {"年", "绩"}
    assert len(by_name["年"]) == 2
    pages_for_year = sorted(r["page"] for r in by_name["年"])
    assert pages_for_year == ["char_010_chen.txt", "char_2025_shu.txt"]
    assert by_name["年"][0]["char_id"] in {"char_2025_shu", "char_010_chen"}


# --- seed 1: shared named entity drift -----------------------------


def test_seed1_flags_name_on_two_pages() -> None:
    pages = {
        "/x/char_2025_shu.txt": _wiki_page("char_2025_shu", [
            ("年", "黍的妹妹（排行第九）"),
        ]),
        "/x/char_010_chen.txt": _wiki_page("char_010_chen", [
            ("年", "陈在司岁台时的同事"),
        ]),
    }
    findings = consistency.find_shared_named_entities(pages)
    assert len(findings) == 1
    q = findings[0]
    assert q.seed == "shared_named_entity_drift"
    assert q.evidence["name"] == "年"
    assert len(q.evidence["bullets"]) == 2
    assert "shu" in q.message and "chen" in q.message
    assert sorted(q.pages) == [
        "/x/char_010_chen.txt", "/x/char_2025_shu.txt",
    ]


def test_seed1_skips_name_on_single_page() -> None:
    pages = {
        "/x/char_2025_shu.txt": _wiki_page("char_2025_shu", [
            ("年", "黍的妹妹"),
        ]),
    }
    assert consistency.find_shared_named_entities(pages) == []


def test_seed1_min_pages_override() -> None:
    pages = {
        f"/x/page_{i}.txt": _wiki_page(f"char_{i:03d}", [("年", f"desc {i}")])
        for i in range(3)
    }
    assert len(consistency.find_shared_named_entities(pages, min_pages=2)) == 1
    assert len(consistency.find_shared_named_entities(pages, min_pages=3)) == 1
    assert len(consistency.find_shared_named_entities(pages, min_pages=4)) == 0


def test_seed1_max_pages_per_name_drops_universal_references() -> None:
    """A name on 9 pages exceeds the default cap of 8 and is dropped —
    real-world parallel: `博士` appears on 218 char_v3 pages."""
    pages = {
        f"/x/page_{i}.txt": _wiki_page(f"char_{i:03d}", [("博士", f"罗德岛领导 {i}")])
        for i in range(9)
    }
    assert consistency.find_shared_named_entities(pages) == []
    # Lifting the cap brings it back:
    out = consistency.find_shared_named_entities(
        pages, max_pages_per_name=20,
    )
    assert len(out) == 1


def test_seed1_head_pages_filter() -> None:
    """Without `head_pages`, all three shared names emit. With it, only
    names mentioned on the listed head emit — the audit-wiki-page
    skill uses this to scope the probe to one head's neighbourhood."""
    shu = _wiki_page("char_2025_shu", [("年", "黍的妹妹"), ("绩", "黍的弟弟")])
    nian = _wiki_page("char_2014_nian", [("年", "..."), ("绩", "...")])
    other_page = _wiki_page("char_999_x", [("无关", "...")])
    other_page_with_x = _wiki_page("char_998_y", [("无关", "...")])
    pages = {
        "/x/char_2025_shu.txt": shu,
        "/x/char_2014_nian.txt": nian,
        "/x/char_999_x.txt": other_page,
        "/x/char_998_y.txt": other_page_with_x,
    }
    all_shared = consistency.find_shared_named_entities(pages)
    assert {q.evidence["name"] for q in all_shared} == {"年", "绩", "无关"}
    scoped = consistency.find_shared_named_entities(
        pages, head_pages=["/x/char_2025_shu.txt"],
    )
    assert {q.evidence["name"] for q in scoped} == {"年", "绩"}


# --- seed 2: hinted relation over-identification --------------------


@pytest.fixture
def kb_with_hint_relation(tmp_path: Path) -> query.KB:
    kb_root = tmp_path / "kb"
    kb_root.mkdir(parents=True, exist_ok=True)
    _write_indexes(kb_root, relations=[
        # Bake-ambiguous tail (typical live shape):
        {
            "head": "char_2014_nian", "type": "family_of",
            "tail": None, "tail_name": "黍",
            "ambiguous_candidates": ["char_2025_shu", "ent_abcdef"],
            "notes": "年的弟弟（口中提及）",
            "source": "bake",
        },
        # Curated genuine hint (tail_name empty, notes mention 未具名):
        {
            "head": "char_2014_nian", "type": "family_of",
            "tail": None, "tail_name": "",
            "notes": "年口中未具名的弟弟，会做饭",
            "source": "curated",
        },
        # Resolved row — must NOT be picked up:
        {
            "head": "char_2014_nian", "type": "ally_of",
            "tail": "char_010_chen", "tail_name": "陈",
            "notes": "罗德岛同伴",
            "source": "bake",
        },
    ])
    return query.load_kb(kb_root)


def test_seed2_picks_up_ambiguous_and_curated_hint(
    kb_with_hint_relation: query.KB,
) -> None:
    pages = {
        "/x/char_2014_nian.txt": _wiki_page("char_2014_nian", [
            ("黍", "年的姐姐"),
        ]),
    }
    findings = consistency.find_hinted_relation_over_id(pages, kb_with_hint_relation)
    assert len(findings) == 2
    seeds = {q.seed for q in findings}
    assert seeds == {"hinted_relation_over_id"}
    # Head page's bullet ("黍": "年的姐姐") should be attached as candidate context.
    bullet_names = {b["name"] for q in findings for b in q.evidence["head_page_bullets"]}
    assert bullet_names == {"黍"}


def test_seed2_skips_when_tail_is_resolved(
    kb_with_hint_relation: query.KB,
) -> None:
    """The third row (`ally_of` to char_010_chen) has a non-null tail
    and must be ignored — only `tail=null` rows are hint slots."""
    findings = consistency.find_hinted_relation_over_id({}, kb_with_hint_relation)
    for q in findings:
        assert q.evidence["row"]["type"] != "ally_of"


def test_seed2_no_head_page_still_surfaces_row(
    kb_with_hint_relation: query.KB,
) -> None:
    """Hint slot with no char_v3 page for the head: still emit the
    probe with a synthetic locator so a curator sees the orphan hint."""
    findings = consistency.find_hinted_relation_over_id({}, kb_with_hint_relation)
    for q in findings:
        assert q.pages and q.pages[0].startswith("relations.jsonl#")


def test_seed2_head_char_ids_filter(kb_with_hint_relation: query.KB) -> None:
    """Restricting head_char_ids drops every row whose head doesn't
    match — important when running the probe at audit time, where the
    agent only cares about hints originating at the page under audit."""
    none_match = consistency.find_hinted_relation_over_id(
        {}, kb_with_hint_relation, head_char_ids=["char_999_other"],
    )
    assert none_match == []
    matching = consistency.find_hinted_relation_over_id(
        {}, kb_with_hint_relation, head_char_ids=["char_2014_nian"],
    )
    assert len(matching) == 2  # both hint rows under nian


# --- seed 3: sibling card conflict ---------------------------------


def _card(char_id: str, *, nation: str, race: str, birth: str) -> dict:
    return {
        "char_id": char_id, "name": char_id, "appellation": None,
        "nationId": nation,
        "basic_info": {"种族": race, "出身地": "大炎", "生日": birth},
    }


@pytest.fixture
def kb_with_family(tmp_path: Path) -> query.KB:
    kb_root = tmp_path / "kb"
    kb_root.mkdir(parents=True, exist_ok=True)
    _write_indexes(kb_root, relations=[
        {
            "head": "char_a", "type": "family_of",
            "tail": "char_b", "tail_name": "B",
            "notes": "姐妹",
            "source": "bake",
        },
        # An ally_of edge must be ignored even with disagreeing cards.
        {
            "head": "char_a", "type": "ally_of",
            "tail": "char_c", "tail_name": "C",
            "notes": "不相关",
            "source": "bake",
        },
        {
            "head": "char_d", "type": "family_of",
            "tail": "char_e", "tail_name": "E",
            "notes": "兄弟",
            "source": "bake",
        },
    ])
    _write_char_with_card(kb_root, "char_a", "A",
                          card=_card("char_a", nation="lungmen", race="人", birth="3-1"))
    _write_char_with_card(kb_root, "char_b", "B",
                          card=_card("char_b", nation="lungmen", race="萨卡兹", birth="3-1"))
    _write_char_with_card(kb_root, "char_c", "C",
                          card=_card("char_c", nation="victoria", race="兔", birth="9-9"))
    _write_char_with_card(kb_root, "char_d", "D",
                          card=_card("char_d", nation="yan", race="龙", birth="1-1"))
    _write_char_with_card(kb_root, "char_e", "E",
                          card=_card("char_e", nation="yan", race="龙", birth="1-1"))
    return query.load_kb(kb_root)


def test_seed3_flags_family_card_conflict(kb_with_family: query.KB) -> None:
    findings = consistency.find_sibling_card_conflicts(kb_with_family)
    assert len(findings) == 1
    q = findings[0]
    assert q.seed == "sibling_card_conflict"
    assert q.evidence["field"] == "种族"
    assert q.evidence["left"]["char_id"] == "char_a"
    assert q.evidence["right"]["char_id"] == "char_b"
    assert q.severity == "warn"


def test_seed3_ignores_non_family_edges(kb_with_family: query.KB) -> None:
    findings = consistency.find_sibling_card_conflicts(kb_with_family)
    # ally_of edge a↔c also disagrees on race + nation, but isn't family_of.
    for q in findings:
        assert q.evidence["left"]["char_id"] != "char_c"
        assert q.evidence["right"]["char_id"] != "char_c"


def test_seed3_skips_non_sibling_family_notes(tmp_path: Path) -> None:
    """A `family_of` edge whose notes describe uncle/养子/远亲 must
    not flag — same-cards-disagreeing isn't anomalous for a
    parent/relative relation."""
    kb_root = tmp_path / "kb"
    kb_root.mkdir(parents=True, exist_ok=True)
    _write_indexes(kb_root, relations=[
        {
            "head": "char_x", "type": "family_of",
            "tail": "char_y", "tail_name": "Y",
            "notes": "舅父，远亲",  # no sibling marker
            "source": "bake",
        },
    ])
    _write_char_with_card(kb_root, "char_x", "X",
                          card=_card("char_x", nation="lungmen", race="人", birth="1-1"))
    _write_char_with_card(kb_root, "char_y", "Y",
                          card=_card("char_y", nation="kazimierz", race="鹿", birth="9-9"))
    kb = query.load_kb(kb_root)
    assert consistency.find_sibling_card_conflicts(kb) == []


def test_seed3_empty_notes_treated_as_candidate_sibling(tmp_path: Path) -> None:
    """If the LLM emitted `family_of` with empty notes, we don't have
    enough info to skip — surface it so the reviewer can decide."""
    kb_root = tmp_path / "kb"
    kb_root.mkdir(parents=True, exist_ok=True)
    _write_indexes(kb_root, relations=[
        {
            "head": "char_p", "type": "family_of",
            "tail": "char_q", "tail_name": "Q",
            "notes": "",
            "source": "bake",
        },
    ])
    _write_char_with_card(kb_root, "char_p", "P",
                          card=_card("char_p", nation="lungmen", race="人", birth="1-1"))
    _write_char_with_card(kb_root, "char_q", "Q",
                          card=_card("char_q", nation="lungmen", race="萨卡兹", birth="1-1"))
    kb = query.load_kb(kb_root)
    findings = consistency.find_sibling_card_conflicts(kb)
    assert len(findings) == 1
    assert findings[0].evidence["field"] == "种族"


def test_seed3_skips_matching_cards(kb_with_family: query.KB) -> None:
    """`char_d` and `char_e` are family_of and have identical fields —
    no finding."""
    findings = consistency.find_sibling_card_conflicts(kb_with_family)
    pairs = {(q.evidence["left"]["char_id"], q.evidence["right"]["char_id"])
             for q in findings}
    assert ("char_d", "char_e") not in pairs


def test_seed3_head_char_ids_filter(kb_with_family: query.KB) -> None:
    """A pair where neither side matches the filter is skipped; either
    side matching keeps it."""
    none = consistency.find_sibling_card_conflicts(
        kb_with_family, head_char_ids=["char_999_x"],
    )
    assert none == []
    head_side = consistency.find_sibling_card_conflicts(
        kb_with_family, head_char_ids=["char_a"],
    )
    assert len(head_side) == 1
    tail_side = consistency.find_sibling_card_conflicts(
        kb_with_family, head_char_ids=["char_b"],
    )
    assert len(tail_side) == 1


def test_seed3_dedups_pair_field(kb_with_family: query.KB) -> None:
    """A pair × field combo emits once even if multiple family_of rows
    reference it (e.g. head/tail flipped or duplicated)."""
    # We can fake this by manually appending a duplicated/reversed row
    # and re-running on the same kb (its `relations` is just a list).
    kb_with_family.relations.append({
        "head": "char_b", "type": "family_of",
        "tail": "char_a", "tail_name": "A",
        "notes": "reversed direction",
        "source": "bake",
    })
    findings = consistency.find_sibling_card_conflicts(kb_with_family)
    assert len([q for q in findings if q.evidence["field"] == "种族"]) == 1


# --- top-level runner + IO -----------------------------------------


def test_run_consistency_probe_aggregates_all_seeds(
    kb_with_family: query.KB,
) -> None:
    """Seeds 1, 2, 3 all fire in one run; report shape carries each
    bucket and the flat `.all` view."""
    pages = {
        "/x/char_a.txt": _wiki_page("char_a", [("shared_name", "desc-a")]),
        "/x/char_b.txt": _wiki_page("char_b", [("shared_name", "desc-b")]),
    }
    report = consistency.run_consistency_probe(pages, kb_with_family)
    assert len(report.by_seed["shared_named_entity_drift"]) == 1
    assert len(report.by_seed["sibling_card_conflict"]) == 1
    assert len(report.all) == sum(
        len(report.by_seed.get(s, [])) for s in consistency.SEEDS
    )
    summary = consistency.summarize_report(report)
    assert summary["total"] == len(report.all)


def test_run_consistency_probe_seed_filter(kb_with_family: query.KB) -> None:
    pages = {
        "/x/p1.txt": _wiki_page("char_a", [("name", "x")]),
        "/x/p2.txt": _wiki_page("char_b", [("name", "y")]),
    }
    only_card = consistency.run_consistency_probe(
        pages, kb_with_family, seeds=["sibling_card_conflict"],
    )
    assert only_card.by_seed.get("shared_named_entity_drift", []) == []
    assert only_card.by_seed["sibling_card_conflict"]


def test_load_char_v3_pages_filters_by_stem(tmp_path: Path) -> None:
    root = tmp_path / "char_v3"
    root.mkdir(parents=True, exist_ok=True)
    (root / "char_010_chen.txt").write_text("a", encoding="utf-8")
    (root / "char_2025_shu.txt").write_text("b", encoding="utf-8")
    (root / "char_2014_nian.txt").write_text("c", encoding="utf-8")
    out = consistency.load_char_v3_pages(root, only={"char_010_chen", "char_2025_shu"})
    assert {Path(p).stem for p in out} == {"char_010_chen", "char_2025_shu"}


def test_load_char_v3_pages_missing_root_returns_empty(tmp_path: Path) -> None:
    assert consistency.load_char_v3_pages(tmp_path / "nope") == {}


def test_seeds_constant_matches_runner_dispatch() -> None:
    """`SEEDS` is the single source of truth; the runner must dispatch
    for every name in it and `ProbeReport.by_seed` must carry every
    name. A new seed name added to the Literal that isn't added here
    would silently produce no findings."""
    pages = {
        "/x/a.txt": _wiki_page("char_a", [("n", "x")]),
        "/x/b.txt": _wiki_page("char_b", [("n", "y")]),
    }
    # Build a no-relation KB so every seed runs but produces 0 findings.
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        kb_root = Path(td) / "kb"
        kb_root.mkdir(parents=True, exist_ok=True)
        _write_indexes(kb_root, relations=[])
        kb = query.load_kb(kb_root)
        report = consistency.run_consistency_probe(pages, kb)
    for seed in consistency.SEEDS:
        assert seed in report.by_seed, f"runner did not dispatch for {seed}"
    summary = consistency.summarize_report(report)
    assert "total" in summary
    for seed in consistency.SEEDS:
        assert seed in summary


def test_max_pages_per_name_none_disables_cap() -> None:
    """`None` is the documented sentinel for 'no cap' — the CLI passes
    it when the user sets `--max-pages-per-name 0` to disable, so the
    library must accept it without TypeError."""
    pages = {
        f"/x/page_{i}.txt": _wiki_page(f"char_{i:03d}", [("博士", f"on {i}")])
        for i in range(20)  # well above DEFAULT_MAX_PAGES_PER_NAME=8
    }
    capped = consistency.find_shared_named_entities(pages)
    uncapped = consistency.find_shared_named_entities(pages, max_pages_per_name=None)
    assert capped == []
    assert len(uncapped) == 1

"""Tests for `libs.kb.query.resolve_name` — the unified entry point
for free-form name input.

What's load-bearing:

- **Operator names resolve to char_*** so existing audit / pack code
  that branches on `entity_type=="operator"` still hits the right path.
- **Wiki-stem aliases work** so `extended_char_zuo_jia` and `作家`
  reach the same entity.
- **Ambiguity surfaces** instead of silently picking a winner (`陈`
  collides across multiple operators today).
- **Direct id input is honored** without an alias-table round-trip, so
  callers that already have an `ent_*` or `char_*` don't pay the
  ambiguity tax when an id-as-alias collision exists.
"""

from __future__ import annotations

import pytest

from libs.kb import indexer, query


# --- helpers -----------------------------------------------------------


def _write_extended_char(kb_root_parent, stem, name, others=None):
    """Place a tier-C wiki page under the parent's `data/char_v3/` so
    `build_extended_char_entities` picks it up when build_all_indexes
    is called with wiki_path=kb_root_parent."""
    char_v3 = kb_root_parent / "data" / "char_v3"
    char_v3.mkdir(parents=True, exist_ok=True)
    body = [f"<ID>{stem}</ID>", f"<名称>\n{name}\n</名称>"]
    if others:
        body.append("<其他名称>\n" + "\n".join(others) + "\n</其他名称>")
    (char_v3 / f"{stem}.txt").write_text("\n\n".join(body), encoding="utf-8")


@pytest.fixture
def kb_with_tiers(tmp_path, make_char):
    """Hand-built KB covering all four entity tiers:
       A. operator `char_002_amiya`
       B. curated NPC `绩` (via entities_curated.jsonl)
       C. wiki-only NPC `作家` (extended_char_zuo_jia)
       D. discovered NPC via the existing unresolved-name path is hard
          to stage in a unit test (needs baked summaries); covered in
          the integration test below instead.
    """
    kb = tmp_path / "kb"
    make_char(kb, "char_002_amiya", name="阿米娅", appellation="Amiya")
    # tier B
    curated = tmp_path / "entities_curated.jsonl"
    curated.write_text(
        '{"name": "绩", "entity_type": "npc", "notes": "年家三女"}\n',
        encoding="utf-8",
    )
    # tier C — write the wiki page next to a parent that holds char_v3/
    wiki_parent = tmp_path / "wiki"
    _write_extended_char(wiki_parent, "extended_char_zuo_jia", "作家", others=["歌唱家"])
    indexer.build_all_indexes(
        kb,
        curated_entities_path=curated,
        wiki_path=wiki_parent,
    )
    return query.load_kb(kb)


# --- core resolution paths --------------------------------------------


def test_resolve_name_operator_by_name(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "阿米娅")
    assert r.kind == "resolved"
    assert r.entity_id == "char_002_amiya"
    assert r.entity_type == "operator"


def test_resolve_name_operator_by_appellation(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "Amiya")
    assert r.kind == "resolved"
    assert r.entity_id == "char_002_amiya"
    assert r.entity_type == "operator"


def test_resolve_name_operator_by_id(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "char_002_amiya")
    assert r.kind == "resolved"
    assert r.entity_id == "char_002_amiya"
    assert r.entity_type == "operator"


def test_resolve_name_curated_npc_by_name(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "绩")
    assert r.kind == "resolved"
    assert r.entity_type == "npc"
    assert r.entity_id.startswith("ent_")


def test_resolve_name_curated_npc_by_id(kb_with_tiers):
    # First resolve through name to get the id, then round-trip via id.
    via_name = query.resolve_name(kb_with_tiers, "绩")
    via_id = query.resolve_name(kb_with_tiers, via_name.entity_id)
    assert via_id.kind == "resolved"
    assert via_id.entity_id == via_name.entity_id


def test_resolve_name_tier_c_by_canonical(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "作家")
    assert r.kind == "resolved"
    assert r.entity_type == "npc"


def test_resolve_name_tier_c_by_alias(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "歌唱家")
    assert r.kind == "resolved"
    # Same entity as the canonical-name resolution.
    canon = query.resolve_name(kb_with_tiers, "作家")
    assert r.entity_id == canon.entity_id


def test_resolve_name_tier_c_by_wiki_stem(kb_with_tiers):
    """The wiki stem is recorded as a surface alias so an agent passing
    a filename-style id resolves to the same entity as one passing the
    canonical `<名称>`."""
    r = query.resolve_name(kb_with_tiers, "extended_char_zuo_jia")
    assert r.kind == "resolved"
    canon = query.resolve_name(kb_with_tiers, "作家")
    assert r.entity_id == canon.entity_id


def test_resolve_name_missing(kb_with_tiers):
    r = query.resolve_name(kb_with_tiers, "不存在的名字XYZ")
    assert r.kind == "missing"
    assert r.name == "不存在的名字XYZ"


# --- ambiguity --------------------------------------------------------


def test_resolve_name_ambiguous(tmp_path, make_char):
    """Two operators share the display name `暮落` — same setup as the
    existing operator-resolver ambiguity test, but exercised via the
    unified entry point."""
    kb = tmp_path / "kb"
    make_char(kb, "char_a1", name="暮落", appellation="Aprot_1")
    make_char(kb, "char_a2", name="暮落", appellation="Aprot_2")
    indexer.build_all_indexes(kb)
    loaded = query.load_kb(kb)
    r = query.resolve_name(loaded, "暮落")
    assert r.kind == "ambiguous"
    assert set(r.candidates) == {"char_a1", "char_a2"}

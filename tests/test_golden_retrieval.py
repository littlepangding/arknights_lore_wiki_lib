"""Golden retrieval suite — codex review #09 P3.

A small set of named questions pinned against the *live* KB at
``kb/data/``. The goal isn't to freeze content answers; it's to catch
regressions in the agent-facing retrieval contracts:

* alias resolution returns the right kind (``resolved`` / ``ambiguous``
  / ``missing``) for the six review-named cases,
* the ``陈`` short-name doesn't drift back into a tier-D noise entity
  after the ``min_event_count`` floor was raised in PR3.2,
* the summary QA pass still surfaces the known summary-without-
  participant drift (one of three real findings on the current corpus),
* the relations table obeys the ``navigation_only ⇔ not is_grounded``
  invariant added in PR3.1 across every collated row.

Skips with a hint if ``kb/data/`` isn't built — these tests need the
real artifacts. Build with ``.venv/bin/python -m scripts.kb.build``."""

from __future__ import annotations

import pytest

from libs.kb import paths, query, relations, summary_qa


_KB_ROOT = paths.default_kb_root()

pytestmark = pytest.mark.skipif(
    not paths.kb_manifest_path(_KB_ROOT).is_file(),
    reason=(
        f"live KB not built at {_KB_ROOT}; run "
        "`.venv/bin/python -m scripts.kb.build` to enable golden tests"
    ),
)


@pytest.fixture(scope="module")
def live_kb():
    return query.load_kb(_KB_ROOT)


# --- 司辰在哪些活动里出现过？ ------------------------------------------


def test_si_chen_alias_resolves_to_curated_npc(live_kb):
    """``司辰`` was missing from the entity index pre-PR3 (codex review
    #09 line 502). The PR3.4 curation added her as a tier-B lore NPC;
    this pins resolution so a future curation churn can't silently drop
    her again. She has no in-game text presence — that's expected;
    resolution is the contract, not appearance count."""
    res = query.resolve_name(live_kb, "司辰")
    assert isinstance(res, query.ResolvedName)
    assert res.entity_type == "npc"
    row = live_kb.entities_by_id[res.entity_id]
    assert "entities_curated.jsonl" in row.get("sources", [])


# --- 特蕾西娅 / 殿下 alias resolution ----------------------------------


def test_teresa_alias_resolves_cleanly(live_kb):
    """``特蕾西娅`` must resolve to a single entity that carries the
    full ``魔王 / 殿下 / 预言家`` alias bundle in one row (codex review
    #09 line 257) — catches the alias-split regression where the bundle
    drifts across multiple entities."""
    res = query.resolve_name(live_kb, "特蕾西娅")
    assert isinstance(res, query.ResolvedName)
    row = live_kb.entities_by_id[res.entity_id]
    bundle = {"特蕾西娅", "魔王", "殿下", "预言家"}
    assert bundle.issubset(set(row["aliases"]))


def test_dianxia_surface_remains_ambiguous(live_kb):
    """``殿下`` is shared between 特蕾西娅 and 喀利喀 (and possibly
    more). The resolver must surface that ambiguity rather than
    silently picking the first match — codex review #09 line 259 flagged
    the no-resolve case; the contract today is ``ambiguous`` with the
    特蕾西娅 entity among the candidates."""
    res = query.resolve_name(live_kb, "殿下")
    assert isinstance(res, query.AmbiguousName)
    assert len(res.candidates) >= 2
    teresa = query.resolve_name(live_kb, "特蕾西娅")
    assert teresa.entity_id in res.candidates


# --- 罗德岛 organization resolution -----------------------------------


def test_rhodes_island_resolves_as_curated_entity(live_kb):
    """``罗德岛`` must resolve to a curated entity (not an operator
    char_id, not a tier-D auto-seed). Pins PR3.4's organization
    coverage — if the curated row is removed, auto-seeding would only
    fire if 罗德岛 hit the ``关键人物`` tag, which it does not (it's
    only ever in ``场景标签`` / narration), so resolution would silently
    break."""
    res = query.resolve_name(live_kb, "罗德岛")
    assert isinstance(res, query.ResolvedName)
    assert res.entity_type == "organization"
    row = live_kb.entities_by_id[res.entity_id]
    assert "entities_curated.jsonl" in row.get("sources", [])


# --- 陈 appearance ranking without one-character noise -----------------


def test_chen_resolves_directly_to_operator(live_kb):
    """``陈`` is a single CJK character — pre-PR3.2 it could land
    alongside tier-D one-event noise entities also surfaced as ``陈``,
    making resolution ambiguous. The ``min_event_count=2`` floor
    introduced in PR3.2 should leave only ``char_010_chen``."""
    res = query.resolve_name(live_kb, "陈")
    assert isinstance(res, query.ResolvedName)
    assert res.entity_id == "char_010_chen"
    # The alias index is what `resolve_name` consults; pinning it
    # directly catches a tier-D noise entity whose surface name `陈`
    # would otherwise re-introduce the ambiguity the floor was meant
    # to suppress.
    assert live_kb.entity_alias_to_ids["陈"] == ["char_010_chen"]


# --- one story-summary omission audit ---------------------------------


def test_summary_qa_surfaces_known_participant_drift(live_kb):
    """The QA pass must continue to flag ``星熊`` at ``act6d5`` — the
    summary tags her as a 关键人物 but the participant index has no
    edge for that event, indicating drift between the summary bake and
    the deterministic participant layer. This regression target was one
    of three findings on the live corpus when PR3.3 shipped; if it goes
    quiet, either the index recovered (unlikely without a re-bake) or
    the detector broke."""
    report = summary_qa.build_qa_report(live_kb)
    hits = {
        (r.char_id, r.event_id)
        for r in report.summary_without_participant
    }
    assert ("char_136_hsguma", "act6d5") in hits


# --- one relation question requiring raw evidence ---------------------


def test_relations_obey_navigation_only_invariant(live_kb):
    """Evidence schema contract from PR3.1: every collated relation row
    carries the ``navigation_only`` flag, and that flag is exactly
    ``not is_grounded(row)``. Catches three regressions in one assert:
    loader skipping the stamp, persistence drift (flag landing on disk
    out-of-sync), and ``is_grounded`` loosening its predicate. Live KB
    today has zero grounded rows (the bake doesn't emit evidence yet),
    so the contract is mostly negative — but the moment a curator adds
    a grounded row, this test guards both branches."""
    assert live_kb.relations, "expected at least one relation row in live KB"
    for row in live_kb.relations:
        assert "navigation_only" in row, f"missing flag: {row!r}"
        assert row["navigation_only"] is (not relations.is_grounded(row)), (
            f"navigation_only out of sync with evidence: {row!r}"
        )

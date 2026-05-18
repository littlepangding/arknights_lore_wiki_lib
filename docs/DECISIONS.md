# Decision Log

> Tracks substantial user instructions and project direction changes.
> Each entry summarizes the user's intent so future sessions have full context.

### 2026-05-17 — PR1 query safety: alias split + bounded output + navigation_only labels

**User intent:** Codex review 09 (`docs/reviews/2026-05-17-codex-review-09-kb-audit-and-exploration.md`) flagged that the KB had the right architectural spine but the *exploration UX* was unsafe for agents: query commands could dump thousands of lines into context (`kb_query grep 特蕾西娅 --in events` = ~21K lines; `char appearances 陈 --source all --min-tier named` = ~5K lines), entity resolution mixed strong identities with summary/wiki-derived weak identities without UX separation, and a concrete alias-normalization bug existed (`殿下` didn't resolve because `<其他名称>` was split by `splitlines()` only, ignoring `;；、,，/`). User approved PR1 (query safety + alias fix) and PR2 (story-page audit), but explicitly said **do NOT wire audit into the wiki generation flow** (`update-lore-wiki`, `get_story_wiki.py`, `get_char_wiki_v3.py`).

**Outcome:** Shipped on branch `pr1-query-safety-alias-fix`. Six changes:

1. **Alias split fix** (`libs/kb/entities.py`). Added `split_aliases(text)` helper that splits on `;；、,，/|` + newlines (NOT on `·` middle dot, which appears inside real names like `卡奇·叙光`). Applied in `build_extended_char_entities` and defensively in `build_curated_entities`. Regression tests use synthetic data so they don't bake in any specific wiki-content claim.
2. **Bounded query output** (`scripts/kb/query.py`). Added `_bounded_output` helper + `--limit / --all / --count / --group event` flags to `grep`, `char appearances`, `entity appearances`. Default `--limit=50`. `--group event` rolls up by event_id; `--count` returns just `{total, by_event?}`. Truncated output carries `total / shown / truncated: true / hint`.
3. **Ranked summary search** (`libs/kb/query.search_summaries` + `scripts.kb.query summary search`). The missing rung between `resolve` and `grep`. Multi-token literal search across baked event + stage summaries; ranks events by total hit count; returns matched/missing tokens + snippet per event. Default `--limit 10`.
4. **Navigation-only labels** on entities + relations. `SourcePack` gained `entity_sources: tuple[str, ...]` + `entity_navigation_only: bool` fields. Tier-A operators and tier-B curated entries are evidence-quality; tier-C `auto_from_wiki` and tier-D `kb/summaries:<关键人物>` entries are flagged `navigation_only`. Relations CLI wraps every row with `navigation_only: true` (current bake has no evidence quotes). The `kb.lookup --md` header surfaces a `⚠️ navigation_only` warning so the human sees it.
5. **1-CJK guardrail** on raw `char appearances`. When the resolved char's display name is one CJK character (`陈` / `年` / `黍` etc.), the CLI prints a stderr warning recommending `safe_appearances` (the audit-safe default). `--allow-short` opts in.
6. **AGENTS_GUIDE refresh.** Removed the stale "draft / not built yet" header (KB IS built). Added a capabilities matrix; added "Trust classes" section (ground truth vs navigation leads vs audit targets); rewrote Example A (`陈` → safe_appearances first) and Example B (`特蕾西娅` → lookup + summary search + bounded grep, not raw grep).

**Why navigation_only matters:** the codex review's `预言家 in 特蕾西娅's <其他名称>` finding (wiki misattribution propagated through alias split) confirms that wiki-derived aliases are leads, not evidence. Labeling them `navigation_only` is the right defense without touching the wiki data itself.

**Tests:** 612 passing (was 598 before PR1) — 8 new helper tests, 4 new search_summaries tests, 2 new alias-split tests, 2 new navigation_only flag tests.

**Out of scope for PR1, deferred:**
- Add evidence quotes to relation bake rows (P2 in review's roadmap).
- Expand `entities_curated.jsonl` for major NPCs (司辰 / 罗德岛 / etc.).
- Default `min_event_count=2` for discovered (tier-D) entities (drops data; needs separate decision).
- Golden retrieval suite (P3).

### 2026-05-17 — PR2 story-page audit (kind dispatch in audit_wiki)

**User intent:** Codex review 09 (`docs/reviews/2026-05-17-codex-review-09-kb-audit-and-exploration.md`) Finding 1 flagged that full generated-page auditing only worked for `char_v3` pages, not story pages — story-wiki audit was design-only per `DESIGN.md:609-611`. User approved PR2 (story audit) but explicitly said do NOT wire it into the wiki generation flow (see entry below).

**Outcome:** Story-wiki audit ships as a new dispatch path inside `scripts.kb.audit_wiki`, alongside the existing char path. Three changes:

1. **`build_source_pack(event_id=...)` anchor.** A third anchor alongside `char_id` / `entity_id`. When set (with no char/entity), the pack pulls candidate stages from the *event's own stages* ranked by literal overlap against the claim; all char / entity fields stay empty. Round-trips through `to_json_dict` / `from_json_dict`. Char/entity anchors always dominate so existing audits stay byte-identical.

2. **Story-side primitives in `libs/kb/audit_wiki.py`.** New `ParsedStoryWiki` dataclass + `parse_story_wiki`; three story passes (`pass_story_tags`, `pass_story_event`, `pass_story_omission`) — the omission pass is Signal 1: chars at speaker tier in the event's stages whose name never surfaces in the page haystack. Claim parsing reuses `parse_claims` (same marker shapes). New `render_story_report` renderer (header lists event_id + 活动名称).

3. **`scripts.kb.audit_wiki --kind char|story|auto`.** Default `auto` detects from path (`stories/` → story; `char_v3/` → char). Kind folds into the run signature so a char↔story rerun on a same-name page invalidates the cache. `PACK_LAYER_VERSION` bumped 2 → 3.

**Tests:** 626 passing (was 612 after PR1). 14 new tests: 10 story-audit primitives in `test_audit_wiki.py` (tag parse, event resolve, omission flag, claim extraction, round-trip render), 4 event-anchored source pack tests in `test_source_pack.py` (overlap ranking, missing-event unresolved, JSON round-trip, char-anchor-priority).

**Live verification:** `audit_wiki --target ../arknights_lore_wiki/data/stories/act12side.txt --no-llm` on the multi-event 多索雷斯假日 page flags `白雪` as a real speaker (13 lines!) the page never names — a true Signal-1 catch. 8 `<剧情高光>` claims parse cleanly.

**Out of scope for PR2 (deferred):**
- Wiring into `update-lore-wiki` SKILL.md (user explicitly disallowed; see next entry).
- Evidence-quote support in relation bake rows (P2 in review roadmap).
- POV-flattening detector (v2 follow-up per V2_ENTITY_PLAN).
- Golden retrieval suite (P3 in review roadmap).

### 2026-05-17 — Audit stays out of wiki generation flow

**User intent:** When proposing to wire newly-built audit capabilities (story-page audit, claim grounding) into `update-lore-wiki` SKILL.md as a post-generation gate, user said: *"I don't think we should do update-flow wiring (don't change the previous wiki generation flow)."*

**Outcome:** Audit harness remains a standalone, user-invoked tool. No modifications to `.claude/skills/update-lore-wiki/SKILL.md`, `.agents/skills/update-lore-wiki/SKILL.md`, `scripts/get_story_wiki.py`, or `scripts/get_char_wiki_v3.py`. Story-page audit (PR2) ships as a new dispatch path inside `scripts.kb.audit_wiki --kind story`; the user decides when to run it.

**Why:** The wiki generation flow is long-stable; adding automatic audit gates risks blocking legitimate updates over false positives. The user prefers to run audits as a separate, deliberate step.

**How to apply:** When adding any new audit / validation / grounding feature, ship it as a standalone command and (optionally) its own skill. Surface integration suggestions to the user separately; never auto-wire into update flow.

### 2026-05-17 — On-disk consolidation: unified top-level `kb/`

**User intent:** Follow-up to the libs/core + scripts/kb reorg. With the Python namespace boundary now visible, the four on-disk KB artifact directories were still scattered (`data/kb/`, `kb_curated/`, `kb_relations/`, `kb_summaries/`). User asked whether to "place them accordingly" too. I'd initially recommended skipping (data dirs vs namespace are different concerns; the rename costs ~2900 file moves in git); user reasoned that a unified top-level `kb/` anchor was the right way regardless, and chose to proceed.

**Outcome:** Three commits on branch `reorg-kb-toplevel`. Mechanical move + central-constant rewrite; no behavior change. ~2900 file renames recorded by git (mostly per-file `git mv` for the committed `kb/summaries/` and `kb/relations/` trees).

1. **Commit 1 — `reorg: consolidate kb_* and data/kb under top-level kb/`.** Four directory moves:
   - `data/kb/` → `kb/data/` (untracked — `mv`, not `git mv`; `data/` now empty and removed)
   - `kb_curated/` → `kb/curated/`
   - `kb_relations/` → `kb/relations/`
   - `kb_summaries/` → `kb/summaries/`
   All directory names flow through four constants at the top of `libs/kb/paths.py` (`KB_DIRNAME` / `SUMMARIES_DIRNAME` / `RELATIONS_DIRNAME` / `CURATED_DIRNAME`); each line changed by hand. `.gitignore` flipped `data/` → `kb/data/`. The one test that asserted the constants by value (`test_default_roots_are_cwd_relative`) was updated. Manifests inside the moved directories hold content hashes only — no in-file path embeds, no migration needed.

2. **Commit 2 — `reorg: align test-fixture path names with new kb/ layout`.** Cosmetic alignment: 9 test files swept (`tmp_path / "kb_summaries"` → `tmp_path / "kb/summaries"` etc) so fixture labels match the production layout. Side-effect: the new fixture paths are now multi-segment, so 6 test files needed bare `.mkdir()` upgraded to `.mkdir(parents=True, exist_ok=True)` defensively to auto-create the `kb/` parent. Tests stayed at 566.

3. **Commit 3 — `docs: update bare data-dir refs after kb/ consolidation`.** 19 doc/skill/schema files swept for the four bare dir-name patterns (`kb_summaries` → `kb/summaries`, `kb_relations` → `kb/relations`, `kb_curated` → `kb/curated`, `data/kb` → `kb/data`). Four layout-tree blocks in READMEs × 2 + CLAUDE.md + AGENTS.md hand-edited to add the new top-level `kb/` entry. DESIGN.md's `On-disk layout` block rewritten to put `kb/` at the anchor with the four subdirs nested under it. DECISIONS.md gets this entry.

**Three `kb/` directories now exist in the tree** (`libs/kb/` = Python package, `scripts/kb/` = CLI subpackage, `kb/` = on-disk data anchor) — each at a distinct parent, no name collision. Roles are clear once explained, and the unified-anchor win is worth the slight overload.

**Risks watched:** stale `__pycache__` (purged before tests); cross-pattern idempotency (verified — none of the new strings contain the old patterns); the user's existing local on-disk state was moved by the `git mv` / `mv` operations (no manual cleanup needed); ~2900 rename entries in the PR diff (GitHub renderer collapses these). Tests stayed at 566 throughout.

### 2026-05-17 — In-repo reorg: `libs/core/` + `scripts/kb/`

**User intent:** With Phase 6 shipped, the lib repo has grown into two product surfaces: original wiki generation (~1500 LOC) and a KB / audit harness (~11500 LOC) sharing ~1000 LOC of utilities. User raised the scope-gap question; surveyed three options (split into two repos with a shared dep, split with duplication, in-repo reorg). Chose **in-repo reorg** to signal the boundary at the directory level without paying for a full repo split — the KB API is still moving (v2 NPC layer queued; embedding retrieval / POV detector deferred), so a hard split would refactor against a moving target. Reserves option 1 (separate repos) for after the KB API stabilizes.

**Outcome:** Three-commit reorg on branch `reorg-libs-core-scripts-kb`. Mechanical move + import rewrite only, no behavior change. Decisions baked in: drop the redundant `kb_` filename prefix on moved scripts; keep `libs/ui.py` at the root (one wiki-gen-only file doesn't earn its own folder); keep tests flat (`test_llm_clients.py` is the only non-KB unit test); no back-compat shims (clean rename — old paths die, sole consumer is the user).

1. **Commit 0 — `tests: import + CLI --help smoke before reorg` (`94fc722`).** Two parametrized smoke tests added as tripwires for the move: `tests/test_import_smoke.py` (37 modules under `libs/` and `scripts/` must import cleanly) and `tests/test_cli_smoke.py` (15 scripts must support `python -m … --help` and exit 0). Baseline 514 → 566 passing.
2. **Commit 1 — `reorg: move libs/{bases,game_data,llm_clients}.py to libs/core/` (`2738521`).** Three shared modules moved into `libs/core/`. 25 files updated across `libs/`, `scripts/`, `tests/` to import the new paths. Tests 566 → 566.
3. **Commit 2 — `reorg: move scripts/kb_*.py to scripts/kb/`.** 9 KB CLIs moved into `scripts/kb/` with `kb_` prefix dropped (invocation form `python -m scripts.kb.build` etc.). ~40 in-script docstring/error-message references updated; 5 docstring references in `libs/kb/*.py` updated; CLI smoke test path list updated. User-facing tool identity labels (`prog="kb_query"`, error prefixes `kb_audit_wiki:`, print labels `kb_build:`) intentionally NOT renamed — those are the tool's stable identity, separate from the module path. Tests 566 → 566.
4. **Commit 3 — `docs: update kb_* / libs.* path references after reorg`.** 22 doc/skill/schema files swept: READMEs × 2, `CLAUDE.md`, `AGENTS.md`, all of `docs/` (DESIGN, AGENTS_GUIDE, DECISIONS, PROMPTS, AUDIT_HARNESS_PLAN, proposals/, schema/), `.claude/skills/` × 3, `.agents/skills/` × 2. Four layout-tree blocks (README × 2, CLAUDE.md, AGENTS.md, DESIGN.md) hand-edited because the sweep only caught path-style refs, not bare-filename layout entries. DECISIONS.md gets this entry.

**Risks watched:** stale `__pycache__` masking import failures (purged before every test run); `kb/relations/` data-dir name vs `scripts/kb/relations.py` script name disambiguation (sweep patterns required `scripts.kb_` / `scripts/kb_` prefix, so bare `kb/relations/` data-dir mentions are safe); `from libs import bases` vs `from libs.bases import …` distinct rewrite shapes (longer-pattern-first ordering).

### 2026-05-17 — Audit harness round 5b/c (source_pack ranker + pool broadening)

**User intent:** After round 5a fixed the budget regression, two open items from the round-4 verification doc remained: (R5b) pack coverage for citation-less prose paragraphs (银灰 雪山事变 root cause — `claimed_source: (无)` fell back to a narrow safe_appearances pool that excluded the actual story events), and (R5c) rare-phrase bonus in the overlap ranker (银灰 act46side/22 lost to broader-overlap stages 03/12 even though it carried the only matching long phrase). The user asked to do both together.

**Outcome:** Three changes in `libs/kb/source_pack.py`, one verification commit. Net: live sweep shows +26 有依据 / −34 不确定 / +5 new 无依据 catches across 8 chars + 银灰.

1. **R5c — rarity-weighted rare-phrase scoring.** New `_claim_long_grams(claim)` extracts CJK 4-grams. `_score_pool` now computes a `rarity` score per stage: sum of `1/N` for each claim 4-gram that appears in `N` pool stages. Single-stage 4-grams contribute 1.0, two-stage 0.5 each, etc. Primary sort key. Initial implementation used pure "unique-to-one" rare-count and missed the 银灰 case because the canonical 4-gram `最关键的` appears in 2 stages (16, 22), not 1; inverse-frequency weighting captures partial uniqueness.

2. **R5b — chunk-max overlap scoring.** New `_claim_chunks(claim)` splits multi-sentence claims at `。/;/\n` terminators (intra-sentence punctuation `，'` stays inside the chunk). `_score_pool` computes `max_chunk` overlap per stage — a stage that strongly grounds one fact wins over a stage that weakly mentions all facts. Sort key sits between rarity and total overlap. Single-sentence claims produce no chunks (chunk-pattern tuple is empty), so the legacy whole-overlap path runs unchanged — no regression for short claims.

3. **R5b — pool-broadening for citation-less claims.** `_safe_appearance_stages` gains an `include_narration` kwarg; `_select_candidate_stages` sets it `True` exactly when no anchored / companion / coarse citation stage resolved. This widens the pool from `speaker / storyset / summary` to also include `participant tier=named/mentioned` rows — required for 银灰's 详细介绍/3 paragraph (act46side has 银灰 only at `tier=named`; narrow pool excluded the entire event). Single-CJK-alias warning rows (`年→今年` false-positive class) are still dropped at the source_pack boundary. The citation-anchored happy path is unchanged — broaden only fires for citation-less prose.

Verification: 4 new tests in `tests/test_source_pack.py` (rare-phrase lift, chunk-max lift, single-sentence no-op, citation-less pool broadening); 514 tests passing. Live sweep at 2026-05-17 11:31–11:42 (gemini-3-flash-preview) and 银灰 standalone at 11:33. 银灰 详细介绍/3 雪山事变 now grounds against `act14side:stage:12` with verbatim 策划棋局 / 还政提案 / 援引经文 / 行刺投毒 evidence (was: "无相关脚本"). 详细介绍/4 produced a real catch — wiki claims 银灰's force can threaten the Victoria fleet but source says 谢拉格 cannot match. surtr trivia/4 caught a geographic error (wiki says village is in 乌萨斯, source says 卡兹戴尔). cqbw, chen, cetsyr each had 2–3 new 无依据 catches.

### 2026-05-17 — Audit harness round 5a (P1 budget regression fix)

**User intent:** The round-4 verification (`tmp/audit/_round4_verification.md`) surfaced that round-4's P1 fix (prepending 详细介绍 to `CLAIM_SECTIONS`) introduced a budget-starvation regression: long-prose pages drained the `--max-claims=10` cap before higher-precision sections (剧情高光 / 战斗表现) ran. cqbw 剧情高光/1 (Scout 假死) and ascln 剧情高光/* were silently skipped. The user's direction: "we should use a very lose max claim."

**Outcome:** Two-line change. (i) `CLAIM_SECTIONS` reordered — 详细介绍 moved from first to last so 剧情高光 / 战斗表现 / trivia get audit slots first when clipping happens; the round-4 docstring rationale rewritten to match. (ii) `--max-claims` default raised 10 → 50 in `scripts/kb/audit_wiki.py`. Verification sweep (8 chars parallel + 银灰) at 2026-05-17 10:01–10:20 audited all claims on 7/9 pages; ascln (60 claims) clipped 10 — but all clipped claims fell inside 详细介绍, exactly as the reorder intended. cqbw 剧情高光/1 verdict preserved as `无依据` (P0b contradiction-marker bypass held). 510 tests still passing. Cost trade: ~3× LLM calls per typical page (chen 10 → 20, cqbw 10 → 41) — acceptable given audit is manual-trigger only, no CI cadence.

### 2026-05-16 — Audit harness fix pass v3 (gemini flash live sweep)

**User intent:** Re-test the v1+v2 fix pass by running the audit harness against a mixed 8-page slate (3 old: chen / amiya / surtr; 5 new: huang / W / cetsyr / ascalon / chongyue) via gemini CLI flash. Confirm the two-round fixes hold in production and surface anything still broken.

**Outcome:** Two new bugs surfaced from the live sweep, fixed inline. Test suite 490 → 493.

- **`_name_mentioned` only checked the canonical display name, not aliases** (`libs/kb/audit_wiki.py`). The amiya page lists chen as `陈晖洁`, Logos as `Logos`, W as `维什戴尔` — none equal to the manifest's `name` field. Result: 100+ false-positive `page_omits_source_speaker` findings on every operator wiki that uses an alias (which is most of them). Fix: build an alias list (`mf.get("aliases")` + display) and pass it into `_name_mentioned`; multi-char aliases use raw substring, single-CJK keeps the boundary rule.
- **Quote-recheck couldn't ground multi-line evidence** (`libs/kb/audit_claim.py`). The LLM commonly concatenates 2–3 non-contiguous source lines into one `<证据>` block (joined by `\n`, `；`, or `……`/`...`). The joined form isn't a contiguous substring of any pack body, so 42 of 80 verdicts in the first sweep landed as `quote_not_in_pack` even when each fragment was verbatim in the source. Fix: `_split_evidence_fragments` splits on `\n` / `；` / `……` / `...`, keeps fragments ≥ 6 chars; if the whole-quote pass misses, retry each fragment via `_ground_one`. First-match wins. Surtr dropped 7 → 1, huang 4 → 0, cqbw 7 → 1.
- **Manifest race on parallel runs** (`scripts/kb/audit_wiki.py`). The original load-modify-save shape was last-writer-wins across processes — an 8-page parallel sweep would silently drop ~6 entries from the manifest. Fix: `_commit_page_entry` re-loads the manifest under a `fcntl.flock` on `manifest.json.lock` and inserts only the current page's entry before saving. The audit work itself runs unlocked; only the final commit is serialised (sub-millisecond).

**Verdict normalizer:** zero malformed verdicts across 160 LLM responses (16 page-runs × 10 claims). The v2 negation-aware scanner is holding.

**Sweep deltas (pre-fix → post-fix):**

| page | quote_not_in_pack | entity_diff total | verdicts |
|---|---|---|---|
| chen | 5 → 1 | 45 → 41 | mostly 有依据 |
| amiya | 9 → 3 | 108 → 99 | 6/10 有依据 |
| surtr | 7 → 1 | 0 → 0 | 10/10 有依据 |
| huang | 4 → 0 | 31 → 28 | 6/10 有依据 |
| W (cqbw) | 7 → 1 | 72 → 72 | 5/10 有依据 |
| cetsyr | 4 → 1 | 0 → 0 | 5/10 有依据 |
| ascalon | 0 → 0 | 80 → 75 | 5/10 有依据 |
| chongyue | 6 → 2 | 13 → 13 | 8/10 有依据 |

Total `quote_not_in_pack` dropped 42 → 9 (–79%). The remaining 9 are likely genuine LLM hallucinations (paraphrased rather than verbatim quotes) — the audit harness correctly surfaces these as unverified.

The remaining entity_diff numbers are dominated by legitimate omission candidates (multi-char NPCs like `阿斯卡纶`, `赫德雷`, `临光`, `推进之王` — none mentioned anywhere on the page under any alias). These are real audit signal; the threshold-tier model (warn ≥ 10 lines, info ≥ 3) lets the curator filter by severity.

### 2026-05-16 — Audit harness fix pass v2 (external review)

**User intent:** External reviewer surfaced nine findings against the prior fix-pass. Most were already addressed by the v1 work; five remained as real correctness bugs in the current code.

**Outcome:** Five targeted fixes + tests. Test suite: 485 → 490 passing.

- **Verdict normalizer inverted negative LLM answers** (`libs/kb/audit_claim.py`). `_normalize_verdict("没有依据")` was returning `有依据` because the substring scan hit `有依据` before any negation token. Rewrote the scanner: uncertain → negative → positive token tables, scanned in priority order; a leading negation char (`没`/`不`/`未`/`非`/`绝`) before `有依据`/`支持` re-routes to `无依据`. Covers `没有依据`, `不是有依据`, `不具有依据`, `没有任何依据`, `不支持`, `未支持`, `这条描述并不是有依据的`.
- **Citation parser ate colon after kind marker** (`libs/kb/citations.py`). `（出自活动：十字路口/生意经）` parsed as `name=':十字路口'` (the colon survived as a literal) → resolver missed the event. Separator class after the kind marker now includes `:` / `：` alongside `/`, `·`, ` - `. Quoted-name colons (`《墟：遗祸》`) unaffected.
- **Composite `<相关活动>` / `<相关角色>` slash-bundles** (`libs/kb/audit_wiki.py`). New `_split_related_names` splits `A/B/C/D：description` into separate names (bracket-aware so `《墟：遗祸》` keeps its inner colon). Used in `pass_xref` and `pass_entity_diff` for events and in `pass_xref` / `pass_relation_navigation` for chars.
- **entity_diff single-char name collisions** (`libs/kb/audit_wiki.py`). `display in wiki.haystack` was substring-matching single-CJK-char names against common words (`年` → `今年`, `年轻`, `年龄`), suppressing real omissions. New `_name_mentioned` requires non-CJK boundary for single-CJK-char names; multi-char names keep raw substring (collisions vanishingly rare for 2+ chars).
- **relation_navigation tail-type filter** (`libs/kb/audit_wiki.py`). `page_missing` was emitting findings for entity-layer tails like `整合运动` (faction), `魔王` (title), `雪怪小队` (group). `<相关角色>` is for *characters*; restricted `page_missing` to `char_*` tails (playable operators). Real NPC speakers still surface via `entity_diff`'s line-count gate.

**Confirmed-not-bugs / deferred:**
- NPC `(何须剑/何须剑)` bare-citation extraction + `extended_char_*` source_pack expansion (#2): real, but the v2 entity layer is the prerequisite — deferred.
- `<详细介绍>` not in `CLAIM_SECTIONS` (#6): prose-section audit needs a separate parse strategy (no inline citations); design change rather than spot fix.
- Skin sources (#4): fewer than ten live pages cite skin material today; not load-bearing for the current sweep.
- Shu false-positive source conclusion (#5): content-specific, requires running the auditor with the v1 stage-selection fixes to verify.

### 2026-05-16 — Audit harness fix pass (Plan D follow-up)

**User intent:** "Go and improve the current implementation" against `tmp/audit/_fix_plan.md` — the unified P0/P1/P2 list compiled from the Plan D production 10-page sweep + an external code review. Every P0 entry was a correctness blocker (the LLM grounding pass had effectively never produced useful verdicts in production), and the P1 entries were the dominant signal-to-noise sources (`entity_diff` flooding, NPC `bake_missing` flood, false `unresolved_char` on `博士`, reverse-direction self-edges).

**Outcome:** All 14 targeted items implemented on branch `kb-audit-skill`. Test suite: 467 → 485 passing (+18 fixture tests covering each fix).

**P0 — blockers (LLM pass was a silent no-op):**
- **P0-1 `parse_claims` regex generalization** (`libs/kb/audit_wiki.py`). Recognises numbered, bullet (any section, padded), and `**bold-heading**` block markers; falls back to blank-line / per-line split when no markers fire (ifrit / NPC formats). Spot-check on the Plan D slate: all 10 pages now parse 13-34 claims (was 0-on-8/10 before).
- **P0-2 cache key includes LLM flags** (`scripts/kb/audit_wiki.py`). Manifest entry carries a `signature` keyed on `pack_layer + mode + llm + model + max_*`; a follow-up `--llm claude` run after a prior `--dry-run` no longer cache-hits silently. A bumpable `PACK_LAYER_VERSION` constant invalidates the entry on behavioural changes to source_pack / audit_wiki.
- **P0-3 loud warning on 0-claim LLM no-op** (`scripts/kb/audit_wiki.py`). Stderr warning when `--llm` was set but `claims_parsed == 0`; stdout summary line now carries `claims_parsed / claims_audited / verdicts={…} / llm_errors`.

**P1 — signal-to-noise + grounding-pack correctness:**
- **P1-1 source_pack coarse-citation overlap ranking** (`libs/kb/source_pack.py`). Coarse `（出自：活动剧情/X）` cites previously expanded to every stage and took the first `max_stages` in event order — chen's `阿发/main_5 ch 05` + 水上跳板 verdicts came back `不确定` because the stage that actually grounded the claim was past stage index 3. The selector now overlap-ranks within the cited event when there are more stages than budget; new `CitationStageRef` discriminates anchored vs coarse.
- **P1-2 modules.txt joins the handbook** (`libs/kb/source_pack.py`). `PACK_HANDBOOK_SECTIONS = HANDBOOK_SECTIONS + ("modules",)` (kept separate from `paths.HANDBOOK_SECTIONS` so the relation-bake source-hash isn't invalidated). `_KIND_SURFACE_TO_SECTION` also maps `干员模组` → `modules`. Closes the false `无依据` class on module-only claims (chen3 `意志之剑`, surtr 钦天司时).
- **P1-3 `entity_diff` thresholds + scoping + alter dedup + role gating** (`libs/kb/audit_wiki.py`). Three thresholds: `MIN_LINES_WARN=10`, `MIN_LINES_INFO=3` (below → suppressed), `CAMEO_TARGET_LINES=5` (target speaks <5 lines in *every* stage of the event → entire event suppressed). Speaker pool restricted to stages where the target (or any alter) actually speaks (`stage_chars`), so anthology events stop flooding. Operator-family alters dedup'd via `char_alters`. Surtr: 21 findings → 3.
- **P1-4 `relation_navigation` self-edge / reverse-direction fix** (`libs/kb/audit_wiki.py`). On reverse-direction rows the "other" endpoint is the *head*'s display name, not `tail_name`; known aliases also filtered. amiya / AMa-10 / shu's own name no longer self-flag.
- **P1-5 `pass_xref` resolver chain** (`libs/kb/audit_wiki.py`). New `_xref_resolve_char`: operator → entity → allowlist (`博士`/`Doctor`). The entity layer catches curated NPCs (`特蕾西娅`, `塔露拉`, `霜星`) that aren't in `character_table`; the allowlist catches the PC.
- **P1-6 NPC `bake_missing` suppression** (`libs/kb/audit_wiki.py`). `extended_char_*` page → single synthetic `no_relation_bake_for_npc` info instead of 14-16 spurious `bake_missing` rows per page. Theresa: 16 → 1.

**P2 — polish:**
- **P2-1** kind-only citation resolves against in-context char_id (chen + `（出自：干员档案）` now lands `archive` cleanly).
- **P2-2** `kb_consistency --head` emits explicit per-seed `skipped (requires char_id-shape stem)` lines + `degraded_seeds` field in JSON.
- **P2-3** CLI `kb_query char alters X` excludes X from the output (internal `char_alters` keeps family-inclusive semantics for source_pack).
- **P2-5** post-LLM quote recheck normalises full-width punctuation, drops whitespace, collapses ellipsis runs; fuzzy fallback (`SequenceMatcher >= 0.85`, min 8-char needle) catches LLM re-quote drift. shu 9/10 misfires expected to drop to ≤1.
- **P2-7** `SIBLING_DIFF_FIELDS` drops `生日` — themed-family birthdays (Sui family 1/1, 2/2, 3/3, …) are intentional, not drift.

**Skipped:** P1-7 `--pack-only` mode (workflow ergonomics; the new cache-key fix already restores the GATE 2 promise — `--no-llm` then `--llm` no longer cache-hits). P2-4 doc drift (only one real reference; fixed). P2-6 relations re-bake for kalts/chen (data work, not harness).

**Live verification.** Smoke-tested deterministic passes on amiya, surtr, theresa (NPC). amiya 87 findings → 95 (warn went 69 → 27 with 18 → 68 info — same magnitude but tiered so the warn band is meaningful). Surtr 21 → 3. Theresa NPC 182 → 5. All 485 tests pass. Source: `tmp/audit/_fix_plan.md` + `tmp/audit/_meta_report.md` (the Plan D production sweep findings).

### 2026-05-16 — Plan C shipped: consistency probe + audit-wiki-page skill

**User intent:** "Start Plan C, after you finished do /simplify" — close out Phase 6 / P-E per the rev-4 lore-accuracy-plan §7. With Plan B's `source_pack` / `audit_claim` / `audit_wiki` live, Plan C adds (i) the cross-page consistency probe `audit_wiki` can't see, and (ii) the gated skill that wraps both into the production audit workflow.

**Outcome:** Three commits on branch `kb-audit-skill` (off `kb-audit-engine`).

1. **C1 — `kb: C1 consistency` (commit `0b3ebff`).** `libs/kb/consistency.py` + `scripts/kb/consistency.py` + 23 tests. Three deterministic seeds (no LLM):
    - `shared_named_entity_drift` — names appearing in `<相关角色>` on ≥2 char_v3 pages. Surfaces every bullet verbatim. Default `max_pages_per_name=8` drops universal references (`博士` on 218 pages, `凯尔希` on 107, `阿米娅` on 82 — these would otherwise flood any agent's context). `head_pages` filter scopes the corpus walk to one audit's neighbourhood.
    - `hinted_relation_over_id` — relation rows whose `tail=null` (curated genuine hints OR bake-ambiguous candidates). For each, the head's char_v3 page's `<相关角色>` bullets are surfaced as candidate over-identifications. The TC-1 黍/弟弟 vector lives here.
    - `sibling_card_conflict` — `family_of` edges (narrowed to sibling-shape via a `notes` heuristic: `兄/姐/弟/妹/胞/孪生/双胞胎`) whose cards disagree on `nationId` / `种族` / `出身地` / `生日`. Direction-insensitive; pair × field dedupe. Live shu-scoped run finds 6 birthday conflicts across the Sui sisters — the kind of question the agent should ask but rarely thinks to.

   Each seed emits a `ProbeQuestion` carrying structured evidence + a `suggested_source_pack` dict the agent can pipe into `kb_source_pack` for the optional LLM verdict (the second gate in the skill). All three seeds accept `head_char_ids` so the skill scopes to one head — without that, a full-corpus run emits 918 shared-name candidates + 60 card conflicts irrelevant to any single audit.

   CLI: `kb_consistency --head <stem> [--seed …] [--markdown]`. Tests cover parser tolerance (Chinese vs ASCII colon, leading bullets, numbered prefixes), each seed in isolation (positive + skip cases), head filters on all three seeds, and the runner's seed selection.

2. **C2 — `skills: audit-wiki-page` (commit `7c3112d`).** `.claude/skills/audit-wiki-page/SKILL.md` (+ `.agents/` mirror). Five-step / three-gate workflow:
    1. identify target + sanity check (`kb_health` + `char alters`).
    2. deterministic audit (`kb_audit_wiki --dry-run`). **GATE 1** — confirm LLM spend.
    3. per-claim grounding (`kb_audit_wiki` w/o `--dry-run`). **GATE 2** — review verdicts; flag `无依据 / 不确定 / quote_not_in_pack`. Re-pack with richer scope where the user wants a second look.
    4. cross-page consistency probe (`kb_consistency --head <stem>`). **GATE 3** — review probes; optional `kb_source_pack` + `kb_audit_claim` follow-ups.
    5. synthesize; hand back the two report paths; ask next.

   Hard rules mirror `update-lore-wiki`: report-only (no writes to `arknights_lore_wiki/`); never call the LLM without a gate; surface malformed output; one report per run (hash-gated manifest in `tmp/audit/`). Explicit non-goals: story-page audits (char_v3 only for v1), POV-flattening detection, auto-rewriting, bulk corpus sweeps.

3. **C3 — Doc updates** (this commit). `docs/AGENTS_GUIDE.md` "Audit recipes" section replaces the legacy `--target story <id>` / `--target char <id>` flag descriptions (rev-2/3 surface that never existed in the live code) with four recipes covering `kb_source_pack` + `kb_audit_claim`, `kb_audit_wiki`, `kb_consistency`, and the end-to-end skill. `docs/README.md` Phase 6 / P-E rows flip from ❌ to ✅; the `libs/kb/` row lists all 17 shipped modules; test count 132 → 467. `docs/DECISIONS.md` records this milestone.

**Live verification.** Full suite 467 passing (442 → 467; +25 from C1 + the joint simplify pass). Live `kb_consistency --head char_2025_shu` on the production KB returns 8 findings (2 shared-name drifts: `神农` / `禾生`; 0 hint over-id; 6 sibling-card conflicts — all Sui sisters' birthdays) in <0.5s. Live `kb_consistency` full-corpus run with default cap returns 60 card conflicts + 12 hint over-IDs + 0 shared-name drifts that pass the universal-reference filter — confirming the scoping caps work end-to-end.

**Branch / PR.** `kb-audit-skill` (3 commits ahead of `kb-audit-engine`, 10 ahead of `origin/main`). Closes Phase 6 / P-E. `gh` is auth'd as `dehuacheng` (read-only); user opens the PR via browser.

### 2026-05-16 — Plan B shipped: source_pack + audit engine

**User intent:** Continue from the Plan A `kb-workbench-foundations`
branch and land Plan B (source pack + LLM claim verdict + six-pass
orchestrator) per the rev-4 lore-accuracy-plan §7. Plan A's primitives
(`kb_health`, `resolve_event`, `char_alters`, `safe_appearances`,
`citations`) were the foundation Plan B composes against. The chen3
freestyle-audit findings were the acceptance target — chen3 archive
quote-magnification, `main_6` 黑蓑 omission class, 水上跳板
paraphrasing.

**Outcome:** Three commits on branch `kb-audit-engine` off
`kb-workbench-foundations`:

- **B1** `libs/kb/source_pack.py` + `scripts/kb/source_pack.py` — the
  central evidence bundle. Citation hints → resolved event/stage/char
  via `_NAME_TO_SECTION` + `_KIND_SURFACE_TO_SECTION`; candidate
  stages selected Priority A (citation) then Priority B (safe
  appearances ranked by literal n-gram overlap), capped at 3 stages
  × 8K chars; handbook collects for the operator family;
  card + relation hints attached; unresolved refs surfaced with
  reason. 15 tests.
- **B2** `libs/kb/audit_claim.py` + `scripts/kb/audit_claim.py` — one
  LLM call against a frozen pack. `<判断>`/`<证据>`/`<说明>` parsed
  per P3b/P4. Evidence quote code-rechecked against pack lines
  (`quote_in_pack` + `grounding_cite` taxonomy `event_stage` /
  `char_section`). 12 tests via injected `query_fn`.
- **B3** `libs/kb/audit_wiki.py` + `scripts/kb/audit_wiki.py` —
  six-pass orchestrator: tags, xref, entity_diff (deduped by
  (char,event), prominence sort), card_check, relation_navigation,
  claim_grounding (LLM via B2, capped by `--max-claims`).
  Hash-gated manifest at `tmp/audit/manifest.json`; report at
  `tmp/audit/<basename>_<ts>.md`. 14 tests.

Live-KB smoke on `char_010_chen` deterministic-only produced 63
findings (52 page_omits_source_speaker, 7 bake_missing, 3
unresolved NPCs = same class as freestyle 绩/颉/神农 hits, 8
infos). 442 tests pass. Plan C (consistency_probe + skill) blocked
on this merging.

### 2026-05-14 — kb/relations bake with flash (not pro)

**User intent:** With `kb/summaries` confirmed complete (461 events / 1937 stages) and `ArknightsGameData` pulled (CI-only delta, no new content), kick off the next remaining headline work — the kb/relations bake — and use `gemini-3-flash-preview` instead of the CLAUDE.md-default `gemini-3.1-pro-preview` to keep cost down.

**Outcome:** Smoke-tested flash on `char_002_amiya` (25s, ~19k tokens, validated output). Full corpus bake (422 chars, ~6.2M-token estimate) started in background on branch `kb-relations` via `.venv/bin/python -m scripts.kb.relations --llm cli --model gemini-3-flash-preview`. Resume-safe (hash-gated manifest) so interruption is cheap. After completion, `kb_build` must re-run to collate per-char files into `kb/data/relations.jsonl`.

### 2026-05-08 — Build an agent-readable knowledge base

**User intent:** Stand up a parsed, searchable KB on top of `ArknightsGameData` so an LLM agent can do ad-hoc lore Q/A, audit new wiki updates, and audit existing wiki pages — all from `arknights_lore_wiki_lib/` as the working root. Code-and-tests should do the deterministic work; LLM access should be offloadable to Gemini CLI / Gemini API / Claude CLI rather than burning the agent's own context. Prompts should be written in Chinese to match the source. Document everything in `docs/` so reviewers (or future agents) can audit the design before any implementation.

**Outcome:** Created `docs/REQUIREMENTS.md` (verbatim user requirements) and `docs/DESIGN.md` (architecture for `libs/kb/`, `kb/data/` raw chunks gitignored, `kb/summaries/` LLM-derived navigation aids in git, retrieval via structured indexes + grep, no embeddings in v1, three-backend LLM dispatch). Implementation deferred pending review.

### 2026-05-08 — KB layout decisions (clarified before design)

**User intent:** Settle four load-bearing layout questions before drafting the design doc, so the design doesn't have to fork on speculation.

**Outcome:** Decisions:
- KB on disk: `arknights_lore_wiki_lib/kb/data/` (gitignored raw + index), `arknights_lore_wiki_lib/kb/summaries/` (in git: LLM-made summaries).
- KB scope: **raw game data only**. Existing wiki summaries (`arknights_lore_wiki/data/`) are an audit target, not a query layer.
- LLM backends: all three (Gemini CLI default, Gemini API, Claude CLI) — user explicitly added "gemini cli as default".
- Retrieval: structured indexes + grep, no embeddings in v1.

### 2026-05-08 — Design revisions after Codex reviews 01 & 02

**User intent:** Run two reviewer passes on the design before implementation. Both reviews landed at `docs/reviews/2026-05-08-codex-review-{01,02-kb-structure}.md`. The user said: *"update your design if you think the critics makes sense"*. Findings were evaluated and applied.

**Outcome:** The following structural changes to `docs/DESIGN.md` (and matching updates to `docs/AGENTS_GUIDE.md`, `docs/REQUIREMENTS.md`):
- **Source families as first-class navigation axis** (replaces `entryType` browse). Four families derived deterministically: `mainline`, `activity`, `mini_activity`, `operator_record` (was `entryType=NONE`, 372/461 events), plus residual `other`. `events_by_family.json` replaces `events_by_type.json`. CLI `--type` becomes `--family`. Empirically verified against current corpus.
- **Sectional character data** replaces the monolithic `<char_id>.txt` blob. Each char now lives at `chars/<char_id>/{profile,voice,archive,skins,modules}.txt` plus `manifest.json` and `storysets.json`. CLI gains `char get <id> --section <name>`.
- **Deterministic char↔event edges** are first-class. Built from handbook storysets via `storyTxt` lookup — empirically 372 / 372 unique linkage with zero ambiguity. Stored in `char_to_events_deterministic.json`. Grep-based edges remain as `char_to_events_inferred.json` (recall floor, never duplicates deterministic edges). Every CLI cross-reference command takes `--source deterministic|inferred|both`.
- **`source_family` and `storyTxt_prefix` are first-class metadata** on every event and stage row.
- **`char_alias.json` is now OPTIONAL enrichment**, not a build prerequisite. KB builds entirely from `ArknightsGameData` if the wiki repo's alias file is absent. (Resolves R01 Finding 3.)
- **Added `## Measurements` section to DESIGN.md** with reproducible commands for every size/count claim — supersedes inline assertions. (Resolves R01 Finding 4.)
- **Open question 6** in DESIGN.md surfaces the pre-existing `.agents/skills/audit-lore-wiki/SKILL.md` issue (R01 Finding 1) — that skill references nonexistent scripts; not introduced by this design but flagged for the user to decide. (Surfaces R01 Finding 1.)
- Root-level `CLAUDE.md` / `AGENTS.md` will get a small KB pointer block. (Resolves R01 Finding 2 — pending separate edit.)

### 2026-05-08 — Design revisions after Codex review 03 (alias readiness)

**User intent:** Third reviewer pass landed at `docs/reviews/2026-05-08-codex-review-03-updated-doc-alias.md`, focused on whether the revised KB design can actually handle aliases from raw game data alone. User asked for the same evaluate-and-apply treatment.

**Outcome:** Empirically verified review's claims (9 duplicate display names; 33/348 curated aliases match `name`; 3/348 match `appellation`; 93/265 curated canonicals not in `character_table` at all). Updated docs to be honest about scope:
- **`Entity model and v1 scope` section added to DESIGN.md.** v1 is operator-centric. NPCs / titles / groups (e.g. `特蕾西娅`, `整合运动`) are addressable only via `grep_text`, not via name resolution. v2 deferred — would add an `entities/` parallel layer keyed by `extended_<slug>` (matching existing `get_char_file_name` convention).
- **`Aliases: where they come from` section added.** Three-tier alias source table (name / appellation / curated file) with measured coverage. `manifest.aliases` content explicitly differs in raw-only vs enriched modes.
- **`extract_data_from_character_table` planned extension to keep `appellation`** (currently dropped). Adds English codename support (Lancet-2, Amiya, etc.). Documented as narrow-scope, not general alias coverage.
- **`resolve_char` renamed to `resolve_operator_name` with tagged-union return** (`Resolved | Ambiguous | Missing`). Surfaces ambiguity for the 9 duplicate names rather than silently picking. Honest naming about operator-only scope.
- **AGENTS_GUIDE.md gains a "what the resolver does and doesn't cover" subsection** with worked Missing → grep fallback example.
- Risks table updated with three new rows (lore-entity coverage gap, curated alias coverage, ambiguity behavior).

### 2026-05-08 — Demote .agents/skills/audit-lore-wiki/ from live skill to design proposal

**User intent:** Asked whether `.agents/skills/audit-lore-wiki/SKILL.md` is a previous incremental update process worth keeping or an orphan. Answer: orphan — `git log --all -- 'scripts/audit*'` returns 0 commits, the skill is `??` (untracked) in `git status`, and the TSVs in `tmp/` are stale 2025-vintage hand artifacts whose mtimes were touched today. The 5-pass framework (tags / coverage / xref / grounding / sticker_loss) is substantive design content though, not noise — directly informs Phase 6 `kb_audit_wiki.py`.

**Outcome:** User said "yes" to demoting. Move file to `docs/proposals/audit-lore-wiki-prior-spec.md`. Future `kb_audit_wiki.py` should reference / adapt this prior spec — the grounding pass especially is what the new audit subsumes.

### 2026-05-08 — Design revisions after Codex review 04 (simplicity / cost / correctness)

**User intent:** Fourth reviewer pass landed at `docs/reviews/2026-05-08-codex-review-04-simplicity-cost-correctness.md`. User asked for the same evaluate-and-apply treatment.

**Outcome:** All four findings empirically reproduced, then applied:
- **M4 measurement command fixed and recorded result corrected.** Earlier draft crashed because `get_char_info_text_prompt` requires `name`; recorded count `~2900` was a transcription error. Verified result: 449 entries in `get_all_char_info`, 444 with name, char-text size median=5484 / p95=9016 / max=11460. Fixed snippet adds the `if v.get('name')` guard.
- **Added M5 measurement** for event-size + stage-count distribution. Verified: 78 events > 50K, 51 > 80K, 35 > 100K, 11 > 150K, 2 > 200K; stages per event median 1, p90 19, max 41, 69 events have >10 stages.
- **Multi-pass summary trigger lowered** from `total_length > 200K` to `total_length > 80K OR stage_count > 10`. Affects ~70-90 events instead of just 2 — actually cost-aware now.
- **Per-character LLM summaries dropped from v1.** Removed `kb/summaries/chars/`, `kb_summarize.py --target chars`, `kb_query summary char`. Char data is already sectional and small; a one-line summary would duplicate `manifest.json`. P2 prompt in `PROMPTS.md` marked DEFERRED for possible v2.
- **Stage-precise deterministic edges restored** in `event_to_chars.json` (was lossy in earlier draft). Added `stage_chars(event_id, stage_idx)` query and corresponding `kb_query event stage_chars` CLI. Updated AGENTS_GUIDE workflow recipe to use `stage_chars` for tight scope rather than overstating what `event chars` guarantees.
- `event_chars` and `stage_chars` now return `Appearance` (with `stage_idx` + `source`) rather than `CharMeta`, matching the data shape and preserving relation metadata.

### 2026-05-08 — Design revisions after Codex reviews 05 (follow-up) and 06 (independent)

**User intent:** Two more reviewer passes landed at `docs/reviews/2026-05-08-codex-review-05-followup.md` (4 findings) and `docs/reviews/2026-05-08-codex-review-06-independent.md` (3 findings, P1/P1/P2 priority). User asked for joint evaluate-and-apply across both, since 06 is independent of the prior conversation.

**Outcome:** Empirically verified each finding (5 nameless `npc_*` records, 23 single-zh-char operators incl. `陈/年/夕/黑/令`, `暮落` collides on `char_512_aprot` + `char_4025_aprot2`, `暮落;沉渊` is line 93 of `char_alias.txt`). All 7 findings applied:

- **Build rule tightened from "any data" to "has `name`"** (R05 #1). 5 nameless `npc_*` records explicitly skipped + listed in build report. Manifest schema requires `name`, so this prevents emitting unusable operator manifests.
- **PROMPTS.md multi-pass threshold synced to DESIGN.md** (R05 #2). Was still saying `> 200 KB`; fixed to `total_length > 80,000 OR stage_count > 10`. Added a callout linking back to M5.
- **`grep_text` made literal-by-default; `--regex` opt-in** (R05 #3). The fallback path is hit hardest by NPC/group names with parens / hyphens / smart quotes, where regex-by-default is brittle. `kb_query grep "<text>" [--regex]` mirrors the API change.
- **Inferred-edge matcher split into three classes** (R06 #1). Class A (canonical names + appellation) has **no length floor** — restores recall on 23 single-char operators. Class B (curated aliases) and C (fuzzy) keep the 2-char floor. Each edge records its `match_class` so consumers can downweight `canonical_short` hits without forced filtering.
- **Audit redesigned to two-signal model** (R05 #4 + R06 #2). Signal 1: entity-coverage diff (catches omissions). Signal 2: claim-level LLM coverage check with `有依据 / 无依据 / 不确定` verdicts (catches wrong attributions + hallucinations between known entities — what entity-diff alone misses). Both run by default. Budget caps baked into `kb_audit_wiki.py` as constants: ≤30 claims/event, ≤15 omission candidates/event, 3 stages × 8K chars per call, ~150K input-token soft budget. `--audit-all` opts out for long mainline events.
- **Curated-alias join now refuses ambiguous canonicals** (R06 #3). When `canonical` collides with a duplicate display name (`暮落` etc.), the alias line goes into a separate `ambiguous_aliases` map keyed by canonical, NOT into either operator's `manifest.aliases`. `resolve_operator_name(沉渊)` returns `Ambiguous([char_512_aprot, char_4025_aprot2])` — auto-attaching to one or both would either be arbitrary or silently broaden alias scope.
- **Risks table expanded:** updated grep-false-positives row to reflect class-aware floors; added rows for audit-cost ceiling and the entity-diff blind spot.

### 2026-05-08 — Design revisions after Codex reviews 07-consistency and 07-independent

**User intent:** Two more reviewer passes landed: `2026-05-08-codex-review-07-consistency.md` (4 findings; P1×2, P2, P3) and `2026-05-08-codex-review-07-independent.md` (3 findings; P1, P2×2, independent of prior context). User asked for a joint update round.

**Outcome:** Empirically reproduced each empirical claim — `司辰` is genuinely absent from `character_table.name`, `appellation`, `char_alias.txt`, and raw `character_table.json` (an embarrassing example I'd written); README / DESIGN.md inline drift confirmed by direct read; `Appearance` / `event_to_chars.json` shape inconsistency confirmed. All 7 findings applied:

- **P3 prompt rewritten and split** (R07c #1). Old single-prompt schema (`<遗漏>` + `<可疑描述>`) replaced with `P3a` (omission verification — Signal 1) and `P3b` (per-claim verdict — Signal 2). Each is per-item, matches the two-signal contract in DESIGN.md exactly. Output tags: P3a uses `判断 / 理由 / 原文证据`; P3b uses `判断 / 证据 / 说明`.
- **`Appearance` and `event_to_chars.json` flattened to one shape** (R07c #2). Both now use one row per `(char_id, stage_idx)`. No more aggregate-vs-flat mismatch. Inferred edges that span K stages produce K rows. Event-level rollup is the caller's responsibility via a `query.py` helper. Inline ASCII layout at DESIGN.md:105 updated to match.
- **Prune rule added to build contract** (R07c #3). `kb_build.py` deletes `events/<id>/` and `chars/<id>/` directories not referenced by the freshly computed manifest unless `--no-prune` is passed; same rule for `kb_summarize.py` against `kb/summaries/events/<id>.md`. Removed paths printed in build report. Closes the stale-file gap when upstream `ArknightsGameData` removes/renames an event.
- **README "01 & 02" status row updated to "01-07"** (R07c #4); inline ASCII shape (DESIGN.md:105) replaced as part of the flatten fix above.
- **Signal 1 broadened with NPC-shaped candidate extraction** (R07i #1). Code-only, regex `[一-鿿]{2,6}` with frequency ≥3 and stage-spread ≥2, blocklist-filtered, capped at top-20 per event. Closes the NPC-omission blind spot. False positives are surfaced to the LLM (P3a) for verdicts, never auto-attributed.
- **`match_class` threaded through `Appearance` and CLI** (R07i #2). Was internal-only despite being doc'd as a consumer-facing mitigation. Now part of `Appearance` and surfaced in `kb_query` JSON.
- **AGENTS_GUIDE.md ad-hoc Q/A example rewritten** (R07i #3). Replaced the impossible `司辰` example with two examples: (A) `陈` — real single-character operator that exercises `Resolved` + `match_class=canonical_short` caveat, (B) `特蕾西娅` — NPC that demonstrates the documented `Missing → grep` fallback path.

### 2026-05-08 — Phase 1 implementation kicked off

**User intent:** "Look at `arknights_lore_wiki_lib/docs/` and start the execution." User confirmed scope = Phase 1 only (paths + chunker + tests) and pytest (over unittest) as the test framework.

**Outcome:** Phase 1 landed:

- `libs/kb/__init__.py`, `libs/kb/paths.py`, `libs/kb/chunker.py` written.
- `libs/core/game_data.py` extended: `extract_data_from_character_table` now retains `appellation` (DESIGN.md "Aliases" pre-req).
- `tests/fixtures/mini_gamedata/` synthetic snapshot built (3 events / 6 stages / 3 chars covering all 4 source families + nameless `npc_*` skip case).
- `tests/test_paths.py` + `tests/test_chunker.py` — 56 tests, green.
- `pytest` added to `requirements.txt`; installed in `.venv`.
- M1–M5 measurement snippets re-run against full game data; numbers match DESIGN.md (461 events / 1937 stages, 372 storyset linked / 0 ambiguous, 444 named chars, etc.).
- **`source_family` classifier amended** to honor `entryType=MAINLINE` ahead of `storyTxt` prefix. Real data has `main_0` (the prologue, entryType=MAINLINE) whose first stage is `obt/guide/beg/0_welcome_to_guide` — a prefix-only rule misclassified it as `other`. Doc rule "mainline | storyTxt starts with `obt/main/` (also matches entryType=MAINLINE)" was implementable as either; now the classifier and DESIGN.md docstring both spell out entryType-first.

### 2026-05-08 — Phase 2 implementation landed (indexer + query)

**User intent:** Continue Phase 2 from the entry points the prior session left in `docs/README.md` and `docs/DESIGN.md#implementation-phases-proposed` — `libs/kb/indexer.py`, `libs/kb/query.py`, and the matching tests, with no LLM use.

**Outcome:** Phase 2 landed:

- `libs/kb/indexer.py` — pure-code builders for the six (or seven, with curated aliases) `kb/data/indexes/*.json` files. Implements: curated alias-file parser, ambiguous-canonical computation, `events_by_family` grouping, deterministic edges from `chars/<id>/storysets.json`, inferred-edge grep with the three-class match floor (canonical / canonical_short / curated; fuzzy reserved as a future class), per-(char, event) deterministic-subtraction rule, the highest-precision-class-wins aggregation per `(char, stage)` row, the flat one-row-per-(char, stage) `event_to_chars.json` shape, the resolver `alias_to_char_ids` index that attaches curated aliases to *all* owners when the canonical collides (so the resolver returns `Ambiguous` rather than picking arbitrarily). Atomic JSON writes via `os.replace`.
- `libs/kb/query.py` — pure-function retrieval API on top of a loaded `KB` dataclass: `load_kb`, family-aware `list_events` / `list_families`, `get_event` / `get_stage_text`, `list_chars` (nation filter), `resolve_operator_name` returning `Resolved | Ambiguous | Missing`, `get_char_section` (single section or `all`), `char_storysets`, `char_appearances` / `event_chars` / `stage_chars` returning `Appearance` (carrying `stage_idx`, `source`, `count`, `match_class`, `story_set_name` per the flat shape), `grep_text` literal-by-default with `regex=True` opt-in, `group_by_event` rollup helper, `get_event_summary` reading from optional `summaries_root`.
- `tests/test_indexer.py` (32 tests) + `tests/test_query.py` (33 tests) — full unit coverage of every public function, plus integration tests that build a real KB on disk via `chunker.write_event` / `write_char` against the mini fixture and exercise the indexer + query end-to-end. Hand-built KB helpers cover the ambiguous-canonical / collision cases that the mini fixture can't reproduce.
- Smoke-tested `parse_curated_alias_file` against the live `arknights_lore_wiki/data/char_alias.txt`: 265 canonicals (matches DESIGN.md "Aliases" measurement); spot-checks for `临光`, `凯尔希`, `暮落` parse correctly.
- Total test count: **127 passing.**

The KB is now retrieval-ready end-to-end *modulo* a `kb_build.py` script (Phase 3) that wires `chunker.write_event` + `write_char` + `indexer.build_all_indexes` into a single command. The `query.load_kb` / `query.*` API can already drive an agent against any KB built by hand; Phase 3 just packages the builder.


### 2026-05-08 — Phase 3 implementation landed (build + query CLIs)

**User intent:** After Phase 2 indexer + query went green, ship Phase 3 alone (no Phase 4 bundling) — the design called this out as the natural validation checkpoint where assumptions either survive contact with the full corpus or get revised before the LLM-using phases pile on. Branch was renamed `kb-phase-1` → `kb-build` to match scope.

**Outcome:** Phase 3 landed:

- `scripts/kb/build.py` — end-to-end deterministic build. Reads `keys.json` (fallback flags `--game-data-path`, `--wiki-path`, `--curated-aliases`, `--kb-root`). Snapshots `data_version.txt` and a 12-char SHA of `clean_script`'s source into `kb/data/manifest.json` so a future build can detect parser-driven cache staleness. Pre-computes ambiguous canonicals once and threads them into both `chunker.write_char` and the indexer so curated-alias attachment is consistent across both passes. Skips the 5 nameless `npc_*` records and lists them in the manifest. Prunes any leftover `events/<id>/` or `chars/<id>/` directory not in the new build (default on; `--no-prune` skips). Emits a printed report + a complete `manifest.json`.
- `scripts/kb/query.py` — argparse subcommand surface mirroring DESIGN.md§"Retrieval pipeline": `event {list,get,chars,stage_chars,stage}`, `family list`, `char {resolve,get,appearances,storysets}`, `grep`, `summary event`. JSON output by default, `--text` flag returns raw chunk text on the three text-returning commands. `char resolve` exits 2 on `Missing` so an agent can branch on exit code alone. Dataclasses + `Resolution` types serialize via `dataclasses.asdict` so the `kind` discriminator is preserved end-to-end.
- Real-data validation: `kb_build` runs in 8.2s against the live corpus and produces exactly the M-series numbers from DESIGN.md — 461 events (`mainline`:18, `activity`:51, `mini_activity`:20, `operator_record`:372, `other`:0), 444 named chars + 5 nameless skipped, 372 deterministic edges across 323 chars, 360 chars with inferred edges, 9 ambiguous canonicals (the documented `暮落 / 郁金香 / Sharp / Stormeye / Pith / Touch / 预备干员-{术师,狙击,重装}` set), 265 curated alias canonicals loaded, 0 storyset warnings. `main_0` correctly carries `storyTxt_prefixes: ["obt/guide", "obt/main"]` (the multi-prefix case). The `圣巡` Sticker-text canary surfaces in `act46side` stage 4 — confirms the `clean_script` Sticker fix flows through to the KB. Idempotent rebuild leaves the file count unchanged. Prune contract verified by injecting fake `events/zzz_dead_event/` + `chars/char_dead_xyz/` and confirming both disappear after rebuild.
- Test suite still **132 passing** — Phase 3 didn't perturb the libs.


### 2026-05-08 — Phases 4 + 5 implementation landed (LLM dispatch + first summarizer)

**User intent:** Bundle Phase 4 (`libs/core/llm_clients.py` — three-backend dispatch) with Phase 5 (`libs/kb/summarize.py` + `scripts/kb/summarize.py`) on one branch (`kb-summarize`) so the substrate ships alongside its first real consumer. Phase 4 alone has nothing to exercise it; pairing with Phase 5 gives end-to-end validation in one PR.

**Outcome:** Phase 4 + Phase 5 landed:

- **`libs/core/llm_clients.py`** — `LLMClient` Protocol + three implementations behind a single `make_client(backend, **kwargs)` factory. `GeminiCLIClient` (default model `gemini-3-flash-preview`), `GeminiSDKClient` (`gemini-2.5-flash`), `ClaudeCLIClient` (`claude-haiku-4-5`, with `shutil.which` check at instantiation per DESIGN.md "raises a clear error if missing"). All three honor `RETRY_LIMIT` / `RETRY_SLEEP_TIME` and surface `LLMError` on persistent failure. Gemini CLI invocation uses `--approval-mode plan` (read-only — refuses to call any tool) instead of `-y` (YOLO auto-approve); strictly safer for batch text-summarization where no tool calls are intended. Claude CLI invocation uses `--print --system-prompt --output-format json --no-session-persistence`, sends the prompt via stdin, and checks `is_error` so zero-exit rate-limit / blocked / model-not-found responses still raise instead of being treated as content. It intentionally avoids `--bare` so subscription/OAuth keychain auth continues to work. Added `query_with_validated_tags(client, system, prompt, required_tags)` helper — same retry-once-with-reminder semantics as `bases.query_llm_validated`, but takes a client directly (used by summarize and reusable for future audit code).
- **`libs/core/bases.py` refactor** — `query_llm` and `query_llm_validated` keep their public signatures but now delegate through `make_client`. The two old per-backend helpers (`query_llm_cli`, `query_llm_gai`) and their duplicated retry logic are deleted; `subprocess` / `time` imports follow them out. Existing scripts (`get_story_wiki`, `get_char_wiki_v3`) call sites stay byte-identical. Added a `TypeError` on unexpected kwargs to catch typos that the old `**kwargs`-blind dispatch would have silently lost.
- **`libs/kb/summarize.py`** — pure module: `summarize_event` for one event, `summarize_all` for the corpus. Routes to single-pass vs multi-pass on the M5 thresholds (`total_length > 80,000` OR `stage_count > 10`). Multi-pass = per-stage `章节概要 + 本章人物` reduce, then a merge call asking for the four event-level tags. Validates with `validate_and_rebuild` after a one-shot retry-with-reminder. Source-hash gate (sha256 over sorted stage filenames + bytes) keeps re-runs free unless `force=True` or the .md is missing on disk. Manifest at `kb/summaries/manifest.json` records the per-event hash + backend + model + generated-at. Prune is part of the contract (matches Phase 3): orphan `kb/summaries/events/<id>.md` files are dropped unless `--no-prune`. Output is markdown with frontmatter (`event_id`, `event_name`, `source_family`, `source_hash`, `passes`, `total_length`, `stage_count`, `backend`, `model`) followed by canonicalized zh tags.
- **`scripts/kb/summarize.py`** — CLI wrapper. `--llm cli|gai|claude` (default reads `keys.json llm_backend`), `--model`, `--event <id>` (repeatable), `--force`, `--no-prune`, `--kb-root`, `--summaries-root`. Reads keys.json for backend-specific defaults (`claude_cli_path`, `claude_model`, `gemini_cli_path`, `genai_api_key`). Exits non-zero if any per-event errors occurred but keeps going through the batch.
- **Real-LLM smoke test** on `story_12fce_set_1` (3,156 chars, single-pass): Gemini CLI returned a complete `<一句话概要> + <核心剧情> + <关键人物> + <场景标签>` block on second try (first attempt was missing `场景标签` — the retry-with-reminder mechanism fired and recovered, exactly as designed). Re-run was a no-op via the source-hash cache. `kb/summaries/events/story_12fce_set_1.md` and `kb/summaries/manifest.json` committed alongside the code as the canonical first artifact.
- **Model-name drift fix:** `keys.json llm_model` and `bases.DEFAULT_CLI_MODEL` were both set to `gemini-3.1-flash`, which the live Gemini API now rejects with `ModelNotFoundError`. Updated to `gemini-3-flash-preview` per the user. Surfaces here because the smoke test would have hung indefinitely without it.
- **`docs/PROMPTS.md` already had the P1 prompts** (single-pass + stage-reduce + merge); summarize.py mirrors them as Python constants. PROMPTS.md remains the canonical reviewable source.
- **Tests:** 184 passing total (132 prior + 27 new in `test_llm_clients.py` + 25 new in `test_summarize.py`). Mock-based throughout — `subprocess.run` and `genai.Client.models.generate_content` are monkeypatched; a `FakeClient` records every `(system, prompt, model)` tuple so call-count and prompt-shape assertions are exact. No real LLM in CI.

### 2026-05-11 — `kb_summarize --estimate` (no-LLM cost dry-run)

**User intent:** "How many tokens are needed to finish the kb summary work?" — asked frequently, so the user wanted it as reusable code + documented in the skill rather than recomputed by hand each time.

**Outcome:** Added `summarize.estimate_remaining()` / `estimate_event_cost()` in `libs/kb/summarize.py` (with `EST_*` output-size guesses and an `EST_CHARS_PER_TOKEN` divisor as tunables) and a `--estimate` flag on `scripts/kb/summarize.py`. The flag skips client construction entirely (no keys.json needed) and prints events-to-run (single vs multi pass), already-done count, total LLM calls, and projected input/output/total chars≈tokens. Honors `--event` / `--force` / `--kb-root` / `--summaries-root`; selection mirrors the real run (no manifest entry or missing `.md` → counts). Documented under Step 2 of the `refresh-kb` skill. Baseline 149/461 → ~312 events, ~559 calls, ~4.2M tokens (~3.8M in / ~0.4M out); a full `--force` re-bake ≈ ~13.2M tokens.

### 2026-05-11 — Live progress output during `kb_summarize` runs

**User intent:** A real (non-`--estimate`) `kb_summarize` run was silent for the entire multi-hour bake. The user wanted it to stream estimated progress per event — "added into the existing kb summary, output during run".

**Outcome:** `summarize_all` now accepts an optional `progress` callback and emits a `ProgressEvent` per event (position, status, running token estimate vs. the run's projected total, elapsed, token-rate ETA). Selection/estimate math is shared with `--estimate` via a new `_classify_run` helper (`estimate_remaining` was refactored onto it). `scripts/kb/summarize.py` passes a printer: `[i/N] <event_id>  +single|+multi  done X/Y ev  ~tok/tok  elapsed  ETA ~…` for writes, `· cached` for hash-skip hits, `✗ TERMINAL …` then stop on a terminal LLM error. The redundant per-event `+ <eid>` enumeration in the final report was dropped (progress already streamed it). `progress` defaults to `None`, so library callers / tests are unaffected (31/31 `test_summarize.py` still pass). README §4 and the `refresh-kb` skill Step 4 updated.

### 2026-05-11 — Lenient tag-format repair before re-asking the LLM

**User intent:** A flash kb_summarize run threw ~150 "missing tags; retrying" lines and 108 hard `LLMError: missing required tags after retry` failures — almost all on the *trailing* tag (`场景标签` for events, `本章人物` for stage-reduce). The user (who used to hand-fix these) asked whether JSON output / a heuristic repair / an LLM reformat call made more sense than blindly retrying. Decision: do the cheap, zero-token heuristic repair first; keep JSON-mode as a separate future call (it only really pays off with schema-constrained decoding, i.e. moving the KB summarizer off the gemini CLI to the `gai` SDK).

**Outcome:**
- `libs/core/bases.py`: added `_find_tag_content_lenient(text, tag)` + `repair_tag_format(text, required_tags) -> (text_or_rebuilt, still_missing)`. Salvages the common near-misses — an *unclosed* trailing tag (body runs to the next tag-ish line / EOF), full-width brackets `【】《》〈〉`, whitespace inside the delimiter `< 标签 >`, and markdown/bold/colon "label" lines (`### 场景标签`, `**场景标签**`, `场景标签：…`) — into canonical `<标签>…</标签>` (exactly what `validate_and_rebuild` would emit, so it's safe downstream). Strategy 3 (label form) requires real decoration (a markdown prefix or a trailing colon) so a prose line that merely starts with the tag word isn't mistaken for the body. If everything's already clean it returns the input untouched.
- `libs/core/llm_clients.py`: `query_with_validated_tags` now runs `repair_tag_format` first and only re-asks if a tag is *still* unrecoverable; on both the retry and the final `LLMError` it logs the offending output's head (`raw head: …`) since the raw response was previously discarded — these failures were undebuggable after the fact. `bases.query_llm_validated` delegates here, so the story/char generators get the same benefit for free.
- Tests: +9 in `test_llm_clients.py` covering each salvage shape, the no-decoration-prose negative case, the still-missing case, and that a salvageable response costs no second call. Suite 212 passing (was 203).
- Not done (deliberate): JSON/`response_schema` output, and re-asking the LLM to *reformat* (a cheaper reformat-only retry could be layered in later as the fallback before raising). Logging now means the next real run will tell us which residual shapes, if any, still slip through.

### 2026-05-11 — Archive every raw LLM response (kb_summarize)

**User intent:** "Each LLM output is expensive and might have value later" — keep the raw responses (including the malformed ones validation throws away, and the pre-canonicalization form of the good ones) in an archive that can be mined or purged later, rather than discarding them.

**Outcome:**
- `libs/core/bases.py`: module-level archive sink — `set_llm_archive_dir(path)` + `archive_llm_output(label, content, *, kind)`. Writes `<dir>/<YYYY-MM-DD>/<label>__<kind>__<HHMMSS_micro>.txt`; best-effort (never raises — a failed archive must not fail a summary); **off by default** so library callers and tests don't litter the working tree. (Also factored a tiny `_tag_block(tag, content)` shared by `validate_and_rebuild` and `repair_tag_format`, and `_sub_label` in `summarize.py` for the per-substep labels — `/simplify` pass.)
- `libs/core/llm_clients.py`: `query_with_validated_tags` gained an optional `archive_label`; when set (and archiving enabled) it stashes every raw response — `__try1` and, if it re-asks, `__try2` — so both the good output and any malformed one are kept.
- `libs/kb/summarize.py`: `_summarize_single_pass` / `_summarize_multi_pass` thread `archive_label`; `summarize_event` passes `event_id` (multi-pass stages get `<event_id>__stageNN`, the merge `<event_id>__merge`). So a full bake produces a per-call paper trail under one date dir.
- `scripts/kb/summarize.py`: resolves the archive dir (`--archive-dir` > keys.json `llm_archive_path` > default `./llm_archive`), `--no-archive` to disable, calls `bases.set_llm_archive_dir(...)` before the run, prints `raw-output archive: <dir|off>`. The `--estimate` path returns before any of this, untouched.
- `.gitignore`: added `llm_archive/` — these are large raw dumps; the validated summaries already live in git.
- Tests: +5 in `test_llm_clients.py` (disabled-by-default, writes-when-enabled, never-raises-on-bad-dir, archives-raw-output, archives-both-attempts-on-retry). Suite 217 passing (was 212). `test_summarize.py` unaffected — archiving stays off unless the global is set, which only `scripts/kb/summarize.py` does.
- Retention is manual: `rm -rf llm_archive/<date>` to purge. No auto-rotation (deliberate — the user wants to decide).

### 2026-05-12 — Completed the kb/summaries full bake (149 → 461)

**User intent:** "Continue the work, first with pro model" — finish the `kb_summarize` bake of the remaining ~312 events using the post-refactor pipeline (heuristic tag repair + raw-output archive from the 2026-05-11 work), starting with the `gemini-3-pro-preview` model.

**Outcome:** All 461 events now have summaries in `kb/summaries/events/`. The `gemini-3-pro-preview` run exhausted its daily quota after only **9 events** (`TerminalQuotaError`, ~23h reset) — so `gemini-3-pro-preview` is not viable for full bakes; **`gemini-3-flash-preview` stays the practical default**. The flash fallback run wrote the remaining 303 events in ~1h28m (~3.3M tokens) with **zero errors** and exactly **one** heuristic-repair retry (`story_mostma_set_1` — model emitted the English-ized tag `<core剧情>`, which the bracket heuristic can't salvage; the reminder-retry recovered it) — versus the ~150-retry / 108-hard-failure storm before the 2026-05-11 repair work, so that fix is confirmed effective. Source-hash cache meant the 9 pro-baked events weren't re-billed. `kb/summaries/events/*.md` (313 files changed: 312 new + manifest) committed; `llm_archive/2026-05-11/` (582 raw responses, 2.3 MB) left for manual purge.

### 2026-05-12 — Lore search/validation accuracy plan (chapter-grounded)

**User intent:** After the assistant fabricated a relationship ("黍 is the cook 弟弟 年 mentioned" — contradicted 黍's own 性别/排行), the user asked for a comprehensive plan to raise search *and* validation accuracy, using that error + the "十二岁兽" enumeration + char-page verification as test cases. Explicit constraints: token cost is acknowledged but secondary to correctness; retrieval should reach raw chapter (`<章节>`) text, guided per-chapter rather than per-event-summary. Also requested a manual a/b/c audit of `arknights_lore_wiki/data/char_v3/char_2025_shu.txt` to surface gaps first.

**Outcome:** Wrote `docs/proposals/lore-accuracy-plan.md`. Manual audit of the 黍 page found: 3 unresolved `<相关角色>` (绩/颉/神农 — NPCs/mentioned-only) + a suspicious `禾生→char_4119_wanqin` resolution; an authoritative-looking but largely *uncited* Sui birth-order (重岳=1/望=2/绩=3/黍=6/年=9/夕=11, only 黍=6 grounded in 档案资料一); event-level cites ("出自《怀黍离》") where chapter-level is needed; no fact card anchoring basics; and the meta-point that the v3 generator *correctly* avoided the 黍/弟弟 trap — so the prompt is fine, nothing *verifies* it. Plan = 6 phases: (P-A) deterministic per-char fact cards + make distilled layers searchable (`kb_query card`, `grep --in`, `event stages`); (P-B) per-stage summaries `kb/summaries/stages/<event>/<NN>.md` via `kb_summarize --stages` (≈ one bake); (P-C) relation network — deterministic co-occurrence graph + LLM-extracted-then-code-verified `kb/relations/<char>.jsonl` (in git, hash-gated, evidence-bearing, **unresolved object → `object:null` placeholder, never a guessed edge**) + curated override file; (P-D) build the Phase-6 `kb_audit_wiki` with passes `tags/xref/entity_diff/card_check/relation_check` (code) + `claim_grounding` (LLM, per-claim 有依据/无依据/不确定 + mandatory verbatim cite from raw `<章节>` chunks, retrieval = the *specific* stage chunks not event summaries); (P-E) run `kb_audit_summaries` over the 461 baked summaries + `kb_audit_wiki` over char_v3 pages; (P-F) `AGENTS_GUIDE.md` guardrail rules (every assertion cites a raw line; summaries are leads not sources; no transitive inference; hinted-but-unnamed → say so) + `refresh-kb` update + new `audit-wiki-page` skill. Adapts the archived 5-pass spec (`docs/proposals/audit-lore-wiki-prior-spec.md`) and Phase 6 of `docs/DESIGN.md`. Awaiting go-ahead on which phase to implement first (P-A is the cheap unlock).

### 2026-05-12 — Phase P-A done: deterministic fact cards + searchable summaries + `event stages`

**User intent:** Implement P-A of `docs/proposals/lore-accuracy-plan.md` — the cheap deterministic unlock.

**Outcome:**
- `libs/kb/cards.py`: `parse_bracket_block` (parses `【字段】值` handbook blocks; a field with no inline value absorbs the following lines — handles `矿石病感染情况`) + `build_card(char_id, char, storysets_linked)` → a JSON card with `name/appellation/nationId` (from `character_table`), `basic_info`/`physical_exam` (parsed from `基础档案`/`综合体检测试`), `objective_record` (`客观履历` verbatim), `archive_sections`, `skin_names`, `module_names`, `storysets`, and a `sources` map tagging each field with its origin table. NPCs/extended chars with no handbook get a card with empty parsed blocks but intact table fields.
- `chunker.write_char` now also writes `chars/<char_id>/card.json` (uses the `linked` storysets it already computed). `paths.char_card_path` added. Card lives inside the per-char dir for layout consistency + free pruning; `kb/data/` stays gitignored (regenerable in ~9s by `kb_build`).
- `kb_query`: new `char card <char_id_or_name>`; new `event stages <event_id>` (per-chapter listing — idx/name/avgTag/length/file/story_txt, straight from the event manifest); `grep --in` gained a `summaries` scope (searches `kb/summaries/events/*.md` — high-signal, no raw-script noise; no-op when summaries_root unset). `query.Match` gained a `source` field (`stage`|`char_section`|`event_summary`).
- Docs: `README.md` §3 + `docs/AGENTS_GUIDE.md` CLI surface updated.
- Tests: `tests/test_cards.py` (8) + 5 new in `test_query.py` (card parsed-from-handbook, unknown→None, `event stages`, unknown event→None, `grep --in summaries` incl. no-summaries-root no-op). Suite 228 passing (was 217).
- Verified live: `char card char_2025_shu` → `性别: 女`, `排行` not in card (correctly — that fact lives in `档案资料一` prose, not 基础档案), full archive-section list, modules `黍证章 / "钦天司时"`, storyset `谓我何求→story_shu_set_1`. `event stages act23side` lists all 章节 with `avgTag`. `grep "岁兽" --in summaries` → 13 hits across event summaries.
- Branch `kb-fact-cards`. Next phases per the plan: P-B per-stage summaries, P-C relation network, P-D `kb_audit_wiki`.

### 2026-05-12 — Plan rev. 2: add WS-0 (tiered participant extraction) before the relation network

**User intent:** Asked whether the plan is "too light on the char to event/chapter mapping" — they'd previously had a heuristic for it — and asked for a more comprehensive design doc to review before proceeding past P-A.

**Outcome:** Revised `docs/proposals/lore-accuracy-plan.md` to rev. 2. The current char↔stage mapping was assessed as too coarse: `indexer.build_char_to_events_inferred` does `body.count(alias)` per stage with only a 13-word blocklist + a per-class length floor, ignores the speaker signal already materialized in the chunk text (`clean_script` rewrites `[name="X"]Y → X:Y`), is substring not token (`年`⊂`年龄`, `W`⊂`World`, `Pith/Touch/Sharp` are English words), and emits only `count`+`match_class` with no confidence tier — so everything built on it (relation co-occurrence, audit `entity_diff`, "who appears in X" Q&A) inherits that noise. Added **WS-0**: a `build_stage_participants` extractor that tiers each char as `speaker` (≥1 line-leading `名字：…` dialogue line — deterministic, the default meaning of "appears in") / `named` (multi-char canonical in narration, or count≥N; ASCII/single-zh aliases require a word boundary) / `mentioned` (lone short/fuzzy hit, kept as recall floor but tier-marked), plus a third orthogonal deterministic edge layer `char_to_events_summary` derived from the `<关键人物>` tag of `kb/summaries` (resolved through the alias index; hash-gated free, no new LLM calls). `event_chars`/`stage_chars`/`char_appearances` gain `tier`; `kb_query` gets `--min-tier`. Added test case **TC-4** ("trustworthy who's-in-this-chapter"). Re-slotted phasing: P-A shipped → **P-B = WS-0** (deterministic, ~free, unblocks the rest) → P-C per-stage summaries → P-D relation network (co-occurrence now built *from* WS-0 edges; relation extraction sourced from chapters where WS-0 puts the char at speaker/named tier) → P-E `kb_audit_wiki` (`entity_diff` thresholds on WS-0 tiers) → P-F audit existing artifacts → P-G guardrails+skills. Ordering note in the doc: P-B before P-C recommended (WS-0 is free and everything downstream is only as good as the edges underneath), but they swap cleanly if the chapter-summary layer is wanted first. Awaiting review/go-ahead.

### 2026-05-12 — Plan rev. 3: close the entity-scope & citation-source contract gaps

**User intent:** A second review of `docs/proposals/lore-accuracy-plan.md` (rev. 2) surfaced six issues: (1) the relation graph can't satisfy TC-2 if `char resolve` is the object gate — named non-operators (绩/颉/神农) get collapsed to `object:null` or mis-resolved (禾生→char_4119_wanqin); (2) `claim_grounding` cites only event `<章节>` text but 黍's 排行 etc. live in handbook archive — valid dossier claims would be marked unsupported; (3) `tier="storyset"` is outside the `--min-tier {speaker,named,mentioned}` enum; (4) event-level `<关键人物>` edges can't carry an honest `stage_idx` until P-C; (5) Python `\b` doesn't do real word-boundary matching for single-CJK / ASCII-in-CJK names (rejects `年走进门`, not just `今年`); (6) the doc said ~3500 stages (actually 1937) and had a swapped phase reference. User: "sure" — fold all six into a rev. 3.

**Outcome:** Revised the plan to rev. 3. Changes: (a) first-class **named non-operator entities** — a relation/citation ref is `{name, entity_type, char_id|null}`; `char_id:null`+`name` set = a real node (lands in a deterministic `kb/data/entities.jsonl`, curated via `entities_curated.jsonl`); `name:null`+`hint` reserved for the genuinely unnamed (TC-1); "did `char resolve` miss?" is no longer the gate, "is there a name?" is. (b) fixed **citation-source taxonomy** — `event:<id>:stage:<NN>:line`, `char:<id>:archive:<section>`, `char:<id>:voice:<key>`, `card:<id>:<field>`; `claim_grounding`'s context bundle now includes the char's own card + handbook + the WS-0-tier-selected event chapters; a handbook-grounded claim is *supported*. (c) WS-0 edges carry separate `source ∈ {storyset,participant,summary}` and `tier ∈ {speaker,named,mentioned}` fields; `source=storyset` always passes `--min-tier`. (d) `summary`-source edges are event-scoped in P-B (surfaced in `event_chars`, not `stage_chars`); P-C upgrades to stage granularity. (e) replaced the naive `\b` shorthand with real per-script boundary logic (ASCII: neighbours not `[A-Za-z0-9]`; single-CJK: don't trust narration grep alone — require `speaker`/`count≥2`/`summary` to promote above `mentioned`) + two-way tests. (f) corrected to 1937 stages; fixed the P-B "unblocks P-E entity_diff + P-D co-occurrence" reference; P-D now ships the entity layer before the relation bake. Phasing order unchanged (P-A shipped → P-B WS-0 → P-C stage summaries → P-D entity layer + relations → P-E kb_audit_wiki → P-F audit existing → P-G guardrails). Awaiting go-ahead on P-B.

### 2026-05-12 — P-B shipped: WS-0 tiered participant char↔stage edges

**User intent:** "start P-B" — implement WS-0 from `docs/proposals/lore-accuracy-plan.md` rev. 3: replace the flat substring-count "inferred edge" pass with a tiered participant extractor, add an event-scoped `summary` edge layer from `<关键人物>`, and expose `--min-tier`.

**Outcome:** New `libs/kb/participants.py` (`build_stage_participants` + `build_char_to_events_summary` + `extract_speaker_names` + helpers). Char↔stage edges are now three layers — `deterministic` (storyset, unchanged, ground truth, always passes `--min-tier`), `participant` (per-stage, `tier ∈ {speaker,named,mentioned}` — speaker = had ≥1 `名字:台词` line; ASCII aliases word-boundary-matched so `W` ⊄ `World` but `W` ⊂ `W走`; single-zh-char aliases need ≥2 hits / a speaker line / a summary hit to clear `mentioned`; deterministic subtraction tightened to per-`(char,event,stage)`), and `summary` (event-scoped, `stage_idx:null`, from baked `kb/summaries/events/*.md` `<关键人物>` resolved via the alias index, hash-gated free, unresolved names reported in the build manifest). Index files: `char_to_events_inferred.json` → `char_to_events_participant.json`, plus new `char_to_events_summary.json`; `event_to_chars.json` merges all three. `query.Appearance` gains `tier`/`spoke_lines`/`mention_count`/`matched_aliases`, `stage_idx` becomes `int|None`, `count`/`match_class` removed from the public type. `kb_query event chars|stage_chars|char appearances` gain `--source {deterministic,participant,summary,all}` (default `all`) and `--min-tier {speaker,named,mentioned}` (default `named`); the old `--source both` is gone. `kb_build` reads `kb/summaries/` (default `./kb/summaries`, `--summaries-root` / non-dir to skip). Live build: 461 events / 444 chars, 372 deterministic + 21,773 participant + 1,487 summary edges, ~10s; 1,991 unresolved `<关键人物>` surface names across 433 events logged for later curation (the named-entity layer is plan phase P-D). Tests: new `tests/test_participants.py` (28 cases incl. the TC-4 regression through `query.event_chars`, ASCII boundary both directions, single-CJK noise, per-stage subtraction, summary parsing/drop/event-scoping); `tests/test_indexer.py` + `tests/test_query.py` updated; full suite 248 passing. Docs updated (README, AGENTS_GUIDE, DESIGN, CLAUDE.md). Branch `kb-participants` (stacked on `kb-fact-cards`). Note: `禾生 → char_4119_wanqin` (a known `char_alias.txt` mis-resolution) now also flows into the `summary` edge layer — out of scope for P-B; the rev-3 plan tracks the fix under the named-entity layer.

### 2026-05-12 — P-C (code): per-stage summaries (`kb_summarize --stages`)

**User intent:** "let's do P-C" — start plan phase P-C from `docs/proposals/lore-accuracy-plan.md`, motivated by wanting to "best utilize the token daily quota" (the per-stage bake is the long pole). Follow-up: "let's use the gemini cli with pro model first" (`--llm cli --model gemini-3.1-pro-preview`).

**Outcome:** `kb_summarize --stages` bakes one navigation summary per `<章节>` → `kb/summaries/stages/<event_id>/<NN>.md` (frontmatter: event_id/event_name/source_family/stage_idx/stage_name/avg_tag/source_hash/generated_at/total_length/backend/model; body: the same 4 tags as an event summary — `<一句话概要>`(≤30字) `<核心剧情>`(≤200字) `<关键人物>` `<场景标签>`). Always single-pass — no stage chunk approaches the multi-pass threshold (max stage ≈ 21K chars). New prompt `USER_PROMPT_STAGE_SUMMARY` (distinct from the P1 multi-pass per-stage *reduce* prompt, which is an internal intermediate). `libs/kb/summarize.py` refactored: the event and stage bakes now share a generic `_run_batch` (hash-gated, persists the manifest after every write so a kill/quota wall mid-bake never loses paid-for work, bails the whole batch on a terminal LLM error) — `summarize_all` / `summarize_all_stages` / `estimate_remaining` / `estimate_remaining_stages` all build `_BatchUnit`s and hand them to it; `summarize_event` (the public single-event API) keeps its `SummaryResult` contract, delegating the LLM+format core to a shared `_produce_event_summary`. `kb/summaries/manifest.json` gains a `stages` section (keyed `"<event_id>/<NN>"`), disjoint from `events`. `paths.stage_summary_path` etc. added. CLI: `kb_summarize --stages [--event …] [--force] [--estimate] [--no-prune]`; `--stages --estimate` reports the dry-run (`~1937 stages, ~13M tokens` corpus-wide); the end-of-run summary now flags `terminal_error` ("re-run to resume"). Pruning extended to `kb/summaries/stages/` (drops stale `<NN>.md` and now-empty event dirs on a full, completed run). Tests: ~18 new in `tests/test_summarize.py` (one-per-stage write + frontmatter + chapter-text-in-prompt, hash-skip noop, `--event` filter, `--force`, prune / no-prune / only-skips-prune, missing-stage-file continues, empty-KB raises, `estimate_remaining_stages` counts-all-then-none, `prune_stale_stage_summaries` direct, event+stage bakes share one manifest); full suite 263 passing. Smoke-tested one stage live (`story_12fce_set_1/00` via `gemini-3.1-pro-preview` — clean output, correct frontmatter/manifest; artifact reverted so the code commit stays clean). **Not done in this commit (tracked follow-up):** the `<关键人物>`→stage-granular `summary`-edge upgrade in `indexer`/`kb_build` — it does nothing until the bake exists, so it can land while/after the user runs the ~1937-stage bake. Docs updated (README §4, AGENTS_GUIDE, DESIGN, PROMPTS §P1b, plan-doc status + P-C row, CLAUDE.md). Branch `kb-stage-summaries` (stacked on `kb-participants`).

### 2026-05-14 — P-D (relations bake code-ready, third slice)

**User intent:** With P-C still running, user asked whether `scripts/kb/relations.py` is "ready and only waiting for the kb/summaries step to finish." Answer: no — only the load/query side had shipped; the bake itself wasn't written. User: "write `scripts/kb/relations.py` + prompt + tests next (so when P-C exits, you can immediately run `kb/relations --estimate` to size it and then bake it)." Writing the bake *code* is parallel-safe with P-C (the script doesn't call an LLM until invoked; only *running* it would compete for the CLI token budget).

**Outcome:** Third slice of P-D shipped — the LLM relation-extraction bake itself, ready to invoke once P-C exits.

- `libs/kb/relations_bake.py`: per-char bake pipeline — `read_char_handbook` (profile + archive + voice), `build_user_prompt` (interpolates char name, vocabulary bullets, sectioned handbook), `parse_relations_block` (semicolon-delimited `type;tail[;notes]` inside `<关系>`; comments / blanks / `无` tolerated; unparseable lines warned not dropped silently), `resolve_tail` (Resolved → entity_id; Ambiguous → null tail + candidates; Missing → drop + warning), `assemble_char_rows`, `produce_char_relations` (one LLM call, validated `<关系>` tag, returns jsonl body + rows + warnings), `bake_relations_all` (hash-gated batch via re-used `summarize._run_batch` — the same loop that powers the summary bakes, parameterised by load/summarize callables), `prune_stale_char_relations`, `estimate_remaining_relations` (no-LLM dry-run; `RelationsCostEstimate` mirrors `CostEstimate`'s shape so the kb_summarize-style display works unchanged). Controlled vocabulary `RELATION_TYPES`: 9 starter types (`member_of`, `ally_of`, `rival_of`, `family_of`, `mentor_of`, `subordinate_of`, `creator_of`, `identifies_as`, `origin_from`). Novel types from the LLM are kept-with-warning, not dropped — keeps the bake's signal while letting the curator decide whether to grow the vocab.
- `libs/kb/relations.py` (extended from the prior commit): `_ensure_row` relaxed to allow `tail: null` (ambiguous-tail case); `parse_curated_relations_file` (same posture as `entities_curated.jsonl`: broken lines collected as errors, build continues); `collate_relations(relations_root, curated_path=None)` walks `kb/relations/chars/*.jsonl` → applies curated override (same (head, type, tail, tail_name) key wins-by-curated) → sorts by (head, type, tail) for diff-stable output. Adds `source: "bake"|"curated"` to each row at collation. Module docstring rewritten — `tail: null` now part of the schema, `RELATION_TYPES` vocab cross-referenced.
- `libs/kb/paths.py`: `RELATIONS_DIRNAME = "kb/relations"`, `default_relations_root()`, `relations_chars_root(rroot)`, `char_relations_path(rroot, char_id)`, `relations_manifest_path(rroot)`, `curated_relations_path(wiki_path)` (sibling of `entities_curated.jsonl`).
- `libs/kb/indexer.build_all_indexes`: gained `relations_root` + `curated_relations_path` kwargs; after the cooccurrence build it calls `relations.collate_relations(...)` and writes `kb/data/relations.jsonl`. Returns `relation_count`, `relation_bake_count`, `relation_curated_count`, `relation_curated_errors` for the manifest / build report. Local-imports `relations` alongside `entities`/`participants`/`cooccurrence`.
- `scripts/kb/build.py`: `--curated-relations` + `--relations-root` flags (same `--wiki-path` lookup pattern as `--curated-aliases`/`--curated-entities`); manifest + printed summary gain the relation counts and the curated-errors flag.
- `scripts/kb/relations.py`: mirrors `scripts/kb/summarize.py`'s shape — `--llm/--model` precedence, `--char` (repeatable), `--force`, `--estimate`, `--no-prune`, `--archive-dir`/`--no-archive`, `--kb-root`, `--relations-root`. Pre-flight loads char manifests + entities.jsonl (errors clearly if either is missing — bake depends on the entity layer being materialised first). Print closes with a "next: re-run `kb_build` to collate" reminder.
- `docs/PROMPTS.md`: new **P2** section (the prompt above) — distinct from the legacy P2 "per-character one-liner" which was deferred in v1; that one renamed to **P2-legacy** to avoid collision.
- Tests: `tests/test_relations_bake.py` (27 cases — parse: missing-tag warns, `无` valid, blank/comment skip, unparseable line warns, semicolons-in-notes tolerated; resolve: 3 outcomes; assemble: missing drops, ambiguous keeps null+candidates, novel type warns; handbook reader: missing sections skipped; prompt assembly: char_name + section headers + vocab listed; end-to-end with `FakeClient`: writes per-char jsonl + manifest, hash-skip on rerun, `--force` re-bakes, `--char` filter, nameless skipped; estimate: classify run-vs-done, no-handbook skipped, `--force` returns everything). `tests/test_relations.py` extended (+12 cases — `_ensure_row` null-tail accept, missing-tail-key reject, non-string-non-null reject; curated parser happy/error/missing; collate merges, empty-when-absent, curated overrides bake, curated adds new, sort order, ambiguous-tail dedup keeps distinct tail_name). Full suite 360 passing (321 + 39).
- Live verification: `kb/relations --estimate` over the real corpus reports **422 chars to bake, ~5.8M input + ~422K output ≈ 6.2M total tokens** (roughly half the stage-summary spend). `--char char_002_amiya --estimate` reports ~18K input + 1K output for Amiya alone — reasonable for a deep operator. `kb_build` now writes an empty `kb/data/relations.jsonl` (`relations: 0 (bake=0, curated=0)`) and the indexer time stays ~10s; `kb_query relations for char_002_amiya` returns `[]` as designed.
- Operational handoff: when P-C exits cleanly, the user runs `.venv/bin/python -m scripts.kb.relations --llm cli --model gemini-3.1-pro-preview`, then re-runs `kb_build` to collate, then `kb_query relations …` becomes meaningful.

### 2026-05-14 — P-D (cooccurrence + relations skeleton, second slice)

**User intent:** P-C bake still running; user asked for the next deterministic chunk that's parallel-safe with the bake. After confirming neither sub-step depends on the bake finishing (both read the WS-0 indexes built by `kb_build`, never `kb/summaries/manifest.json`), settled on shipping the cooccurrence layer + the relations load/query skeleton now and deferring the LLM relation bake until P-C exits (two concurrent LLM bakes would contend for the same CLI client / token budget).

**Outcome:** Second slice of P-D shipped — the relation-graph substrate per `docs/proposals/lore-accuracy-plan.md` rev. 3.

- `libs/kb/cooccurrence.py`: deterministic char-pair table built from the merged `event_to_chars` index. Two cardinalities per pair: `co_stage_count` (distinct `(event_id, stage_idx)` cells where both chars hold edges at the *same* stage — the high-signal metric) and `co_event_count` (distinct events where they both appear, including via event-scoped `summary` edges; superset of `co_stage_count`). `min_tier` gate defaults to `named` (mirrors `query.char_appearances`); deterministic edges always pass. `sample_events` is capped (default 3) so a pair co-starring in dozens of events stays a bounded line. Output: `kb/data/cooccurrence.jsonl`, sorted by `(a, b)` lex.
- `libs/kb/relations.py`: skeleton-only load/query module. Row shape `{head, type, tail, source_event_ids?, notes?, confidence?}`; `type` is a free string until the bake commits a controlled vocabulary against live data. `write_relations_jsonl` validates the three required keys before any bytes hit disk (atomic-write contract preserved); `load_relations` returns `[]` when the file is absent so pre-bake CLI calls degrade silently. Helpers: `relations_for(rows, entity_id)` (head-or-tail match), `relations_between(rows, a, b, *, directed=False)` (undirected by default — agent rarely knows the assertion direction), `list_relation_types`.
- `paths.cooccurrence_jsonl_path` + `paths.relations_jsonl_path` added.
- `indexer.build_all_indexes` runs `build_cooccurrence` after the entity build, writes the JSONL, and returns `cooccurrence_pair_count` + `cooccurrence_stage_total` for the manifest / build report.
- `scripts/kb/build` propagates both fields into `manifest.json` and the printed summary.
- `libs/kb/query`: KB struct gains `cooccurrence: list[dict]` + `relations: list[dict]` (both `[]` when files absent). New public functions: `cooccurrence_for_char` / `cooccurrence_top` / `cooccurrence_between`, plus `relations_for_entity` / `relations_between_entities` / `list_relations`.
- `scripts/kb/query`: new `relations` group with two sub-trees — `relations cooccur for|top|between` (always populated) and `relations for|between|list` (typed assertions; empty until bake). The split mirrors the rev-3 framing: cooccurrence is the deterministic substrate the typed graph rides on.
- Tests: `tests/test_cooccurrence.py` (21 cases — stage-vs-event semantics, summary-edges-don't-inflate-stages, default-min-tier-drops-mentioned, deterministic-bypasses-min-tier, lex pair order, sample-events cap, three-char triangle emits three pairs, JSONL round-trip, query helpers + argument-order normalisation) and `tests/test_relations.py` (10 cases — round-trip, missing-file empty, malformed rejected loud, undirected default, directed filter, distinct-types-sorted). Full suite 321 passing (290 prior + 31). Live-verified end-to-end against the real corpus: `kb_build` produces 17,691 pairs spanning 92,363 stage co-appearances in ~10s; corpus top pair Nian/Wang at 945 co-stages × 274 events (sisters, hunt-festival mainstays — ground-truth pass); Amiya's top co-stars are the expected Rhodes Island cast (Haak, Wang, Kal'tsit, Nian); `relations for char_002_amiya` returns `[]` as designed.
- Deferred to the next P-D slice (after the P-C bake exits): `scripts/kb/relations.py` — the LLM relation-extraction pass that reads each char's handbook + appeared chapters and emits typed assertions into `kb/data/relations.jsonl`. The `cooccurrence.jsonl` produced now is its candidate-pair list.
- Branch: `kb-relations` off the now-merged `main` (PR #9 brought P-A → P-D entity layer in; this branch builds on top). The bake continues in the original worktree on `kb-stage-summaries`, untouched by these changes (separate paths; atomic writes on both sides).

### 2026-05-13 — P-D (entity layer, first slice): `entities.jsonl` + `kb_query entity …`

**User intent:** P-C bake was in flight (the user's to run, multi-hour). User asked whether the next plan phase could run in parallel; the answer was yes — P-D's entity layer is deterministic, reads only `character_table` / `char_alias.txt` / baked `kb/summaries/`, and never writes to anything the bake touches. Confirmed: "yes" → "just work on main" → after the surfaced constraint that switching off `kb-stage-summaries` while the bake holds an unstaged tracked file (`kb/summaries/manifest.json`) would corrupt resume state, settled on developing P-D as commits on the in-flight branch and sorting out branch structure once the bake finishes.

**Outcome:** First slice of P-D shipped — the entity layer per `docs/proposals/lore-accuracy-plan.md` rev. 3. No relation bake yet (deferred; that one is LLM-bound and would compete with P-C for tokens).

- `libs/kb/entities.py`: `build_entities(...)` produces three row classes — **operator** (`id = char_id`, aliases = `name`+`appellation`+curated `char_alias.txt` when unambiguous), **curated NPC** (from optional `<wiki>/data/entities_curated.jsonl`; `id = "ent_<6hex>"` from sha256 of utf-8 name bytes), **auto-seeded unknown** (from `<关键人物>` surface names in baked event + stage summaries that no operator alias resolves). Precedence: a curated entry whose `name` is an operator alias is dropped with a warning (operator wins); an auto-seed whose `name` is already curated is dropped silently. `name:null` hints stay outside (the parser requires `name`, so TC-1's "hint, never a guessed id" is structurally honest). Output: `kb/data/entities.jsonl` (gitignored, regenerable; one JSON object per line, operators sorted first).
- `paths.entities_jsonl_path` + `paths.curated_entities_path(wiki_path)` helpers added; build wires into the existing `indexer.build_all_indexes` (local-imports `entities` to avoid the same circular-import shape `participants` has).
- `scripts/kb/build`: `--curated-entities` flag with the same `--wiki-path`-lookup pattern as `--curated-aliases`; entity counts + curated errors/warnings surface in the manifest and the printed report.
- `libs/kb/query` + `scripts/kb/query`: KB struct gains `entities`/`entities_by_id`/`entity_alias_to_ids`. New `entity` subcommand group: `resolve <name>` (tagged sum `ResolvedEntity | AmbiguousEntity | MissingEntity` mirroring `resolve_operator_name`'s shape; returns rc 0 on resolve, 1 on missing), `list [--type ...]`, `get <entity_id>`. The operator-only `char resolve` stays; the new `entity resolve` is the broader gate the rev-3 plan calls for.
- `tests/test_entities.py`: 20 cases — `synthetic_entity_id` determinism, operator-row aliases incl. `name==appellation` dedup + curated-skip-when-ambiguous, curated-parser happy/missing-file/operator-type-rejected/bad-line accumulation, curated-build drops operator collisions, auto-seed skips curated names, top-level integration with all three sources + the `阿米娅`-collision warning case + operator-first sort, round-trip I/O, alias-index multi-target rows. Full suite 288 passing (268 prior + 20). Smoke-tested CLI on the mini fixture (`entity list / resolve / get`) — output shape matches the schema in the entities.py docstring.
- The unresolved `<关键人物>` names already surfaced by `kb_build`'s manifest (1,991 names across 433 events from the prior P-B run, plus whatever the in-flight stage bake adds) become auto-seeded `entity_type="unknown"` rows the next time `kb_build` runs against summaries — the curator's punch list for promoting 绩/颉/神农/罗德岛/叙拉古/上尉/etc. into typed entries via `entities_curated.jsonl`.
- Deferred to a P-D follow-up (after the bake finishes): the co-occurrence graph built from WS-0's tiered edges (deterministic, ~free) + the relation-extraction LLM bake (`kb/relations/<char_id>.jsonl`, hash-gated, evidence-bearing). Co-occurrence is the natural next deterministic step once P-C is done.
- Branch: commits live on `kb-stage-summaries` for now (the only safe place to write while the bake holds `kb/summaries/manifest.json`); to be cherry-picked onto a clean `kb-entities`-off-`main` once the bake completes.

### 2026-05-12 — P-C follow-up: stage-granular `summary`-source char↔stage edges

**User intent:** "you should continue" — finish the P-C follow-up flagged in the prior entry (wiring `indexer`/`kb_build` to read `kb/summaries/stages/`).

**Outcome:** `participants.build_char_to_events_summary` now reads `kb/summaries/stages/<event_id>/<NN>.md` in addition to `events/<id>.md`: each `<关键人物>` of a baked stage summary becomes a *stage-scoped* `summary` row (`stage_idx` = the chapter index), suppressed when a deterministic edge already links `(char, event, stage)`; the event-scoped row from `events/<id>.md` is kept only for `(char, event)` pairs *not* covered by any stage-scoped row (the stage breakdown subsumes it — partial bakes stay honest). `unresolved` names are merged (sorted/deduped) across both layers. No `indexer`/`kb_build`/`query` API change — the existing call picks up `kb/summaries/stages/` automatically; a stage-scoped `summary` row flows into `stage_chars`/`char_appearances` (it has a real `stage_idx`). +5 tests in `tests/test_participants.py` (stage-scoped rows, stage subsumes event-scoped, per-`(char,event,stage)` deterministic subtraction, unresolved merged across layers, inversion includes stage rows); full suite 268 passing. Live-verified: baked `story_12fce_set_1/00`, ran `kb_build` → `summary_edge_count` 1487→1488, `char_503_rang` picks up `{event_id: story_12fce_set_1, stage_idx: 0, source: summary}` (was event-scoped before); artifacts reverted. Docs updated (AGENTS_GUIDE, DESIGN, plan-doc P-C row + status). Branch `kb-stage-summaries` (2nd commit).

### 2026-05-14 — Schema illustration page (`docs/schema/`)

**User intent:** Visualize the KB's concept-level shape (character / NPC / story / event / edge layers / queries) — not the actual data graph — as an interactive HTML page committable to GitHub and viewable on the web, so weaknesses in the agent's lookup/exploration paths surface visually rather than only as buried text in DESIGN.md. Should be maintainable as the KB evolves.

**Outcome:** New `docs/schema/` folder: `index.html` (Cytoscape.js + fcose + dagre loaded from jsDelivr, CDN-pinned versions), `schema.json` (53 nodes, 80 edges, 9 layers — the single source of truth), `README.md` (Pages setup + maintenance rule). Layers cover gamedata · curation · raw KB · derived indexes · LLM-baked summaries · logical concepts · query/audit surface · published wiki · agent. Each node carries `summary` / `details` / `path` / `module`; nodes with a `weakness` field surface a warning callout in the side panel and can be highlighted via a top-bar toggle. `built: false` / `"wip"` flags work-in-progress nodes (`der-relations`, `der-cooccur`) so the picture reflects the current branch state, not just the design. Wired from `docs/README.md` (Files table) and root `CLAUDE.md` (KB section). Pages serves from `/docs` on `main` once enabled in repo settings → live at `https://<owner>.github.io/<repo>/schema/`; htmlpreview.github.io works as a no-setup fallback. Direct view on github.com does not work (GitHub's file viewer doesn't execute JS). The schema is hand-curated, not code-generated — maintenance rule documented in `docs/schema/README.md` lists when to edit `schema.json` (new module / new index / new query subcommand / changed edge derivation rule / promoting WIP→merged). Authored in worktree `worktree-kb-schema-viz` off main; current `kb-relations` branch's WIP modules (`cooccurrence.py`, `relations.py`) are represented as `built: "wip"` so the picture stays accurate until those land.

### 2026-05-16 — rev-4 design + Plan A foundations (P-E start)

**User intent:** After the relations bake merged, audited `char_010_chen` against the live KB and freestyle-verified five wiki claims. The session produced two artifacts that the user later flagged for code review: (a) a worktree plan `~/.claude/plans/linear-gathering-quasar.md` that designed a two-signal audit harness; (b) an `AUDIT_HARNESS_PLAN.md` mirror in the lib repo. Review #1 (six findings, three P1) showed that the rev-3 design in `docs/proposals/lore-accuracy-plan.md` was the canonical source and that the harness plan was off-direction; review #2 (five findings) reframed the audit as an **agent workbench**, not a one-shot batch verifier. The user asked: "update the design to address these issues; give me a staged implementation plan." Then "yes, start Plan A."

**Outcome:** Two commits on a new branch `kb-workbench-foundations` off origin/main.

1. `docs: lore-accuracy-plan rev 4` (commit `789efff`): the design doc grows from rev 3 (two-signal pipeline) to rev 4 (workbench framing). Five primitives — `kb_health`, `safe_appearances`, `source_pack`, `claim_grounding`, `consistency_probe` — replace the implicit "single audit run" model, splitting deterministic retrieval from the gated LLM verdict. WS-3 table renames `relation_check` → `relation_navigation` (the live relation bake carries no quote/evidence fields, so it can only flag mismatches, never *support* a claim — re-bake with quotes deferred). Citation taxonomy splits Input (irregular `claimed_source` strings) from Output (canonical `grounding_cite`); a new `module:<char_id>:<module_name>` kind covers module-resident lore. §7 adds a staged implementation plan: Plan A (foundations, no LLM), Plan B (`source_pack` + audit engine), Plan C (`consistency_probe` + skill), Plan D (production runs). `AUDIT_HARNESS_PLAN.md` is parked with a SUPERSEDED banner + a "what survives, where" table mapping each idea forward.

2. `kb: workbench foundations — Plan A` (commit `c84459c`): all five deterministic primitives.
    - **A1 `kb_health`** — `libs/kb/health.py` + `scripts/kb/health.py`. Counts events/chars/event-summaries/stage-summaries/entities/cooccurrence/relations/char-relation-files; per-family event distribution from the build manifest; per-event/char hash-staleness against the summary + relations bake manifests. `--no-staleness` skips the hash recompute. Real KB: 461 events, 1937 stage summaries, 444 char-relation files, 1693 relation rows, all clean. Full-staleness run ~0.6s on the live corpus.
    - **A2 `query.resolve_event`** — `libs/kb/query.py`. Mirrors `resolve_operator_name`'s tagged-union contract (`ResolvedEvent | AmbiguousEvent | MissingEvent`). Direct event_id match short-circuits; otherwise exact name. 459/461 event names are unique; the two known collisions (`起点` for gnosis/nearl2, `小队长` for ifrit/melan) correctly surface as Ambiguous. CLI: `kb_query event resolve <name-or-id>`.
    - **A3 `query.char_alters`** — `libs/kb/query.py`. Operator-family lookup via `char_<id>_<slug>` → strip trailing digits. Real-KB validation found 18 alter clusters with zero false positives (chen / amiya / skadi / texas / siege / nearl / ghost / lava / kroos / aprot / angel / excu / fang / greyy / halo / kalts / leizi / noirc / swire). Bidirectional — querying from any sibling returns the whole family. CLI: `kb_query char alters`.
    - **A4 `query.safe_appearances`** — `libs/kb/query.py`. The freestyle-audit answer to the `年`/`今年` false-positive class. Defaults to `{deterministic, summary}` + `participant@speaker`; `--include-narration` widens to named/mentioned **except** for single-CJK aliases (`年`, `黍`, `颉`, `W`), which still require speaker because `count ≥ 2` is defeated by Chinese substrings (`今年`/`年幼`/`年龄` each contribute a hit). The `Appearance` schema gains `warnings: tuple[str, ...]` — `single_cjk_alias` is attached when every matched surface is 1-char CJK, so downstream consumers can deprioritise the row during grounding. CLI: `kb_query char safe_appearances`.
    - **A5 `libs/kb/citations.py`** — best-effort parser for the wiki's `（出自…）` citation strings. Survey of `arknights_lore_wiki/data/char_v3/` found ~1500 unique surface forms; the parser handles full-width / half-width parens, `《》` / pair-balanced ASCII `"` / CJK curly quotes, `/` / `·` / ` - ` separators, `章节《X》` chapter wraps, `；`/`、` multi-target splits, suffix annotations (`剧情`, `档案总结`, `相关trivia`, `章节`, `正文`). Distinguishes `event_stage` / `event_summary` / `char_section` / `module` / `unknown`. Corpus check: 97.6% recover at least the name slot; 44.3% recover both kind + name. Per-slot `kind_parsed` / `name_parsed` / `sub_parsed` booleans let the downstream resolver pick a fallback strategy.

- **Tests:** +35 across `tests/test_health.py` (6), `tests/test_query.py` (15 — event resolver, char_alters, safe_appearances), `tests/test_citations.py` (19). Total suite 401 passing (up from 366), zero regressions.
- **No LLM** anywhere in Plan A. Plan B's `source_pack` consumes these primitives; `claim_grounding` is the only LLM call in the audit engine and it freezes the pack as its entire context, verbatim-cite code-rechecked.
- **Branch / PR:** `kb-workbench-foundations` (2 commits ahead of `origin/main`). `gh` is auth'd as `dehuacheng` (read-only on `littlepangding/arknights_lore_wiki_lib`); the user opens the PR via browser.

### 2026-05-17 — 博士 as first-class KB entity (scope expansion)

**User intent:** While auditing the Kal'tsit ↔ 博士 relationship via the KB, the user observed that 博士 (the player avatar / mainline protagonist) is structurally absent from the typed query surface — `char resolve` returns missing, the entity layer only auto-seeds an `unknown` placeholder (`ent_76be2e`, sources=`kb/summaries:<关键人物>`, 5 `first_event_ids`), the relation bake produces zero rows mentioning him across all 444 operator files, and `event_to_chars` doesn't pick him up from summary 关键人物 lists. The user's directive: "博士 is the main character (the player is basically 博士), we should have a very detailed info since it is in many events/stories." The KB is to treat 博士 as load-bearing, not a placeholder.

**Outcome:** Mid-depth treatment landed same session. Five-piece implementation:

1. **`protagonist` entity_type** added to `libs/kb/entities.py` (`ENTITY_TYPES` tuple + `EntityType` Literal). v1 has exactly one such row.
2. **Curated entity row** at `arknights_lore_wiki/data/entities_curated.jsonl` (new file): `{"name": "博士", "entity_type": "protagonist", "aliases": ["博士", "Doctor", "Dr.", "{@nickname}"], ...}` — collapses `entity resolve 博士|Doctor|Dr.` to `ent_76be2e` (sha256("博士")[:6]).
3. **Hand-curated dossier** at `kb/curated/chars/ent_76be2e/{profile,archive,voice_about}.md` (new `kb/curated/` top-level directory, parallel to `kb/summaries/` / `kb/relations/`, all committed). ~6.5K chars of narrative content built from existing KB material: identity timeline (1090 sarcophagus / 1094 Babel betrayal / memory wipe / current era), per-event narrative beats across all major arcs (Babel, Chernobog, Victoria, Praesidius, Kal'tsit-revival), and sampled operator-voice excerpts grouped by relationship type.
4. **New build artifact `entity_to_events_summary.json`** — `libs/kb/participants.py::build_entity_to_events_summary` is a parallel to `build_char_to_events_summary` keyed by `entity_id` for non-operator entities (operators stay in the char-keyed index). Same stage-vs-event precedence rules. Wired into `libs/kb/indexer.py::build_all_indexes`. Live KB: 2854 non-operator entities with edges (mostly auto-seeded unknowns); 博士 has 28 summary edges across mainline + side activities.
5. **CLI surface** in `scripts/kb/query.py`:
    - `entity get <id> --section profile|archive|voice_about|all [--text]` — reads `kb/curated/chars/<id>/<section>.md`.
    - `entity appearances <id>` — non-operator entity's summary-source appearance rows.

**Path decision:** Originally proposed `kb/data/chars_special/` but `data/` is a top-level gitignore and the un-ignore exception couldn't reach back inside Git's excluded directory. Moved to `kb/curated/chars/<entity_id>/` at the lib repo root — already in git, symmetric with `kb/summaries/` / `kb/relations/`, no gitignore surgery needed.

**Tests:** +9 across `tests/test_entities.py` (1: `protagonist` type round-trip through curation), `tests/test_participants.py` (4: entity-keyed summary builder — operator filter, ambiguous drop, stage-subsumes-event, empty-summaries-dir), `tests/test_query.py` (4: dossier section reader + entity_appearances + load_kb wiring). Suite 502 passing (up from 467), zero regressions, `kb_build` runs cleanly with `--curated-entities` against the live corpus (`entities: 3298 (operators=444, curated=1, auto-seeded=2853)`).

**What's deliberately NOT done in this scope:** No `event_to_chars` augmentation (still operator-keyed; non-operator appearances are accessed via the new `entity_to_events_summary.json`). No `kb_voice_about` LLM bake (would require ~444 operator-voice extraction calls — "Full" option, deferred). No protagonist-typed treatment inside `card`/`cooccur`/`relations` query surfaces (operators-only by design; protagonist data lives in the dossier instead).

### 2026-05-17 — V2 entity & grounding layer (four-tier model)

**User intent:** While auditing the NPC pipeline, the user surfaced that `extended_char_*` wiki pages bypass claim grounding entirely (the `relation_navigation` pass short-circuits with `no_relation_bake_for_npc` and the source pack carries no handbook anchor). Asked for a plan, then expanded the ask: "we need to handle not only the extended_char_xxx, but also potentially free form name request." Locked the four-tier model — operator / curated NPC / wiki-only NPC / discovered name — and the strategy: unify all four behind one resolver and one tier-aware source pack rather than building a separate NPC-only audit path.

**Outcome:** Three-commit branch `v2-entity-layer` (PR pending).

**Commit 1 — entity registry expansion + name resolver:**
- `build_extended_char_entities` walks `<wiki>/data/char_v3/extended_char_*.txt` and seeds one `entity_type='npc'` row per page; wiki stem recorded as a surface alias so resolvers match either `extended_char_zuo_jia` or `作家`. Operator/curated collisions surface as warnings. Live KB: +474 tier-C entities (11 collisions dropped: `Mantra`, `德米特里`, `博士`, etc.).
- `build_auto_seeded_entities` gains `min_event_count` floor (default 1 = legacy; pass 2+ to drop one-off `<关键人物>` mentions). Filtered names ride the manifest.
- `query.resolve_name(s)` — unified entry point returning `Resolved(entity_id, entity_type) | Ambiguous(candidates) | Missing(name)`. Single name-in entry point all downstream code calls.
- New on-disk index `kb/data/indexes/name_to_entity_id.json` (4645 aliases) so external tools can resolve names without loading the full KB.

**Commit 2 — tier-aware source pack:**
- `build_source_pack` accepts an `entity_id` param. For operator entities (or `char_id=...`) the existing code path runs byte-identical. For non-operator entities, a dedicated branch builds a pack from `entity_to_events_summary` appearances, overlap-ranks candidate stages through the same `_materialize_stage` helper as operators, and loads curated dossier sections from `kb/curated/chars/<entity_id>/`.
- SourcePack envelope gains six additive optional fields (`entity_id`, `entity_type`, `entity_name`, `entity_aliases`, `curated_dossier`, `entity_appearances`) so older JSON packs still deserialize.
- Live verification: `作家` (`ent_dab856`, tier C) → 7 appearances, 3 ranked stages, 0 curated; `博士` (`ent_76be2e`, protagonist) → 28 appearances, 3 stages, 3 curated dossier sections.

**Commit 3 — CLI surfaces + audit dispatch:**
- New `scripts/kb/lookup.py` — `kb.lookup <name-or-id>` (free-form read path). JSON default, markdown via `--md`. Ambiguity exits 2 with candidates; missing exits 1.
- `scripts/kb/audit_claim.py` and `scripts/kb/source_pack.py` accept `--entity-id` and `--name` alongside the legacy `--char-id`. Resolver runs on `--name`; ambiguous exits 2.
- `scripts/kb/audit_wiki.py` resolves the wiki's `<ID>` through `resolve_name` before building the pack so NPC pages route through the tier-aware path instead of producing empty packs.
- `libs/kb/audit_wiki.py:pass_relation_navigation` — the synthetic `no_relation_bake_for_npc` short-circuit is replaced with two granular info findings (`no_handbook` + `no_relations_bake`). Both surface to the report so the reader understands *why* the verdict context is thinner.

**Tests:** 566 → 594 (+28). Operator audit on `char_010_chen` byte-identical (53 deterministic findings, 20 claims parsed) — confirmed via dry-run regression.

**What's deliberately NOT done in this scope:**
- **LLM-baked NPC relations** — no handbook to ground a bake against. A future bake would reuse stage appearances as input; that's a different prompt + cost profile.
- **Alter consolidation** — chen / chen2 / chen3 as one logical record. The plan exposes `char_alters()` already; merging them is v3.
- **Embedding-based name resolution** — literal + fuzzy is the v2 floor.
- **POV-flattening detector** — orthogonal; tracked separately under Phase 6 v2 follow-ups.

Full design lives in `docs/V2_ENTITY_PLAN.md`.

### 2026-05-17 — PR3 non-operator grounding hardening (schema evidence + tier-D floor + summary QA + curation)

**User intent:** Codex review 09 §4–§5 flagged that non-operator grounding was weak in two ways: (a) baked relation rows lacked evidence (a curator-grounded row couldn't be distinguished from an ungrounded one, agents could cite either as if it were a citation), (b) tier-D discovered entities polluted name resolution with one-off `<关键人物>` mentions (mostly wiki artifacts or LLM misattributions), and (c) major non-operator entities the wiki references constantly (`司辰`, `罗德岛`, `卡兹戴尔`, `整合运动`, ...) were entirely missing from the entity layer. User approved PR3 (four sub-pieces below) and PR4 (golden retrieval suite) as the closeout of the review's roadmap; PR3 is code-only / no LLM-spend, evidence-field re-bake deferred to a separate future ask.

**Outcome — four sub-pieces, bundled into one commit:**

**PR3.1 — relation evidence fields + derived `navigation_only`:**
- `libs/kb/relations.py` row schema gains four optional fields: `source_section`, `quote`, `loc`, `confidence`. None are required; the bake emits none of them today.
- New helper `is_grounded(row)` returns `True` iff both `source_section` and `quote` are non-empty strings; `loc` / `confidence` refine grounded rows but don't gate grounding.
- Loaders (`load_relations`, `load_char_relations_file`, `parse_curated_relations_file`) stamp a derived `navigation_only` flag on every row via `_stamp_navigation_only` — `True` when ungrounded. Recomputed at every load, never persisted (the writer strips the flag before write), so the derived value can't drift from the underlying evidence.
- `source_pack.RelationHint` carries the four evidence fields and honors the loader-set flag (was hardcoded `True`).
- CLI: the blanket `_label_navigation_only` helper in `scripts/kb/query.py` is removed — the loader sets the flag, so `relations for / between / list` emit the truthful per-row value (currently `True` for every baked row; a future curator-grounded row in `relations_curated.jsonl` would arrive `False`).

**PR3.2 — tier-D `min_event_count` default 1 → 2:**
- `build_auto_seeded_entities`, `build_entities`, `indexer.build_indexes` library defaults flipped to 2. The CLI flag `--min-event-count` defaults to 2; pass 1 to opt back into the legacy keep-everything behavior (useful for QA inspection of one-off mentions).
- Rationale: a `<关键人物>` name that appears in exactly one event is almost always either a typo, a wiki misattribution, or a one-shot character the graph doesn't need. Promoting it to a tier-D entity pollutes name resolution (every `kb.lookup` ambiguity gains tier-D candidates) without buying anything.
- Live impact: tier-D auto-seeded entities drop from 2425 → 247 (89% noise filtered). `kb.entity resolve 预言家` no longer ambiguates against a wiki-misattribution-only entity.

**PR3.3 — `kb.summary_qa` read-only QA CLI:**
- New `libs/kb/summary_qa.py` + `scripts/kb/summary_qa.py`. Four deterministic passes over baked event summaries: (i) unresolved `<关键人物>` surfaces (names no alias index maps), (ii) tier-D singletons (`entity_type='unknown'` with exactly 1 distinct event), (iii) role-phrase / sentence-noise patterns (`…干员`, `…博士的…`, trailing-period names, possessive descriptors), (iv) summary-asserts-operator-but-no-participant-edge (the summary says they were there; the raw script doesn't speak / mention them — likely LLM misattribution).
- Output: markdown report to stdout or `--output`; `--json` for tooling. No LLM. Read-only.
- Live findings on the current corpus: 1085 total — 866 unresolved, 0 tier-D singletons (the new floor handles them), 216 role-phrase candidates, 3 summary-without-participant findings (real audit signal — `星熊` / `诗怀雅` for `act6d5`, `银灰` for `story_slchan_set_1`).

**PR3.4 — `entities_curated.jsonl` expansion (+43 entries, hand-vetted):**
- 8 organizations (`罗德岛`, `整合运动`, `莱茵生命`, `深海猎人`, `巴别塔`, `PRTS`, `教廷`, `叙拉古七大家族`).
- 13 locations (`卡兹戴尔`, `龙门`, `乌萨斯`, `维多利亚`, `叙拉古`, `哥伦比亚`, `炎国`, `伊比利亚`, `萨米`, `谢拉格`, `卡西米尔`, `林尼凯尔`, `拉特兰`).
- 22 NPCs — primarily tier-D promotions from the QA report's highest-frequency non-role-phrase auto-seeds (`恩希欧迪斯`, `费德里科`, `维娜`, `恩雅`, `克丽斯腾`, `卡尔`, `马丁`, `查丝汀娜`, `雅拉`, `马修`, `瓦利亚`, `汉克`, `查德`, `尤塔`, `尤吉`, `卢卡`, `卡门`, `凯特`, `乔迪`, `帕特尔`, `巴蒂`) plus the review's flagship missing case (`司辰`).
- User-vetted before write: collisions with operator aliases (`莱娜`, `玛恩纳`, `玛嘉烈·临光`) explicitly skipped. Zero `entity_curated_warnings` after rebuild.
- Live: every codex-flagged missing case (`司辰`, `罗德岛`, `卡兹戴尔`, `整合运动`, `恩希欧迪斯`, `PRTS`) now resolves through `kb.entity resolve` and `kb.lookup`. Promoted tier-D entities keep their existing `entity_to_events_summary` indexes (synthetic_entity_id is name-deterministic, so the curated row claims the same `ent_<6hex>`).

**Tests:** 655 passing (was 626 after PR2). 29 new: 9 relation evidence + navigation_only tests in `test_relations.py`, 1 new auto-seed singleton-default test + tweaks to 3 existing tests in `test_entities.py`, 19 summary_qa primitives in new `tests/test_summary_qa.py` (walk_key_chars, four pass implementations, render report empty/clean).

**What's NOT in PR3 (deferred):**
- **Re-baking relations with evidence-emitting LLM prompt** — token-spend ask; the user said "surface that as a separate proposal with cost estimate before touching." For now every baked row stays `navigation_only=True` and the schema is ready.
- **Golden retrieval suite (PR4)** — `tests/golden_retrieval/` pinning expected resolution behavior for the review's six questions. Next PR.
- **Audit subscription to navigation_only** — the audit prompt builder *can* now branch on `RelationHint.navigation_only`, but the actual prompt copy hasn't been updated to surface grounded `quote`s differently from ungrounded notes. Cosmetic; ships when the grounded rows actually exist.
- **Role-phrase normalization at summary-parse time** — the QA report flags them; auto-fixing them at the participant-extraction layer is a different change (touches `participants.parse_key_chars`) and the user hasn't asked for it.

### 2026-05-17 — PR4: golden retrieval suite (codex review #09 P3)

**User intent:** Lock the six review-named retrieval scenarios as
regression tests against the live KB so future agent-usability drift
fails loudly. Goal isn't to freeze answers; it's to pin the agent-
facing contracts (resolve_name `kind`, summary-QA detections,
relation `navigation_only` invariant).

**Outcome:** New `tests/test_golden_retrieval.py` — 7 tests, one per
review bullet (with 特蕾西娅 / 殿下 split into two cases for the
ambiguity contract). Module-level `skipif` makes the suite a no-op
when `kb/data/manifest.json` is absent, so CI environments without a
built KB skip cleanly with a hint to run `scripts.kb.build`. No new
production code, no LLM spend. 663/663 tests pass on the live KB.

**Cases pinned:**
- 司辰 → `ResolvedName` against the PR3.4 curated NPC entry (zero raw text — curation is the contract).
- 特蕾西娅 → resolves to a single entity carrying the full `魔王/殿下/预言家` alias bundle.
- 殿下 → `AmbiguousName` with ≥2 candidates including the 特蕾西娅 entity.
- 罗德岛 → resolves as curated NPC/organization (catches: a removed curated row would silently break since 罗德岛 isn't in any `<关键人物>` tag).
- 陈 → resolves to `char_010_chen` and is the ONLY entity named 陈 (catches: `min_event_count` floor regression).
- act6d5 / 星熊 → `summary_qa.build_qa_report` continues to flag the known participant-drift finding.
- relations → every collated row obeys `navigation_only ⇔ not is_grounded(row)`.

### 2026-05-17 — PR5: relation evidence prompt + parser (code-only)

**User intent:** Address codex review #09 P2.2 (add evidence quotes to
relation bake rows). PR3.1 added the schema (`source_section`,
`quote`, derived `navigation_only`); PR5 makes the bake actually emit
those fields so a future paid re-bake will populate them.

**Outcome:** Code-only landing — prompt + parser updated, regression
test added, single-char sample run on `char_010_chen` proves the new
prompt produces parseable grounded output. No full re-bake yet.

**Shipped (no LLM spend in CI):**
- `USER_PROMPT_RELATIONS` extended: line format
  `type;tail;notes` → `type;tail;source_section;quote;notes`. Source-
  section + quote are now required per assertion; the prompt explicitly
  asks for verbatim ≤50字 quotes and forbids ASCII `;` in any field
  (CJK `；` inside quotes is fine — `split(";", 4)` makes the
  delimiter unambiguous).
- `parse_relations_block` switched from regex to `str.split(";", 4)` —
  handles trailing `;` with empty notes (real LLM output shape) and
  preserves CJK punctuation in quotes. `_LINE_RE` replaced by
  `_MIN_FIELDS` / `_NOTES_FIELD` constants. Dropped the now-unused
  `re` import.
- `assemble_char_rows` writes `source_section` + `quote` on every
  resulting row; rows without them land in `parse_warnings` and are
  dropped (curator's punch list).
- `EST_RELATIONS_OUT_CHARS` 1000 → 2500 to reflect the new row size.

**Bug caught during sample run — `--char X --force` was pruning the
other 443 chars' relation files.** `bake_relations_all` passed
`set(selected)` (the filter) to `prune_stale_char_relations`, treating
everything-not-in-`only` as stale. Recovered via `git restore` since
`kb/relations/` is committed. Fix: suppress prune when `only` is set;
only full-corpus runs may prune. Regression test:
`test_bake_only_filter_does_not_prune_other_chars`.

**Sample evidence (`char_010_chen`):**
- LLM call: 1, ~16k in / ~16k out / 32s wall / ~$0.05.
- Emitted: 5 assertions, all 5-field, all with verbatim handbook quotes.
- After resolve: 2 kept (`origin_from→龙门`, `member_of→罗德岛`), 3
  dropped as unresolved tail (`龙门近卫局`, `龙门近卫局特别督察组`,
  `维多利亚皇家近卫学校` — these need curated entity entries to
  reach the ground-truth tier).
- Both kept quotes pass verbatim substring grounding against the
  chen handbook. `char_010_chen.jsonl` is the first row in the table
  with `navigation_only=False` after the next `kb_build`.

**Full re-bake estimate (deferred to a paid run):**
- 422 LLM calls, ~5.96M input + ~1.06M output ≈ ~7.02M tokens total.
- At Gemini 3.1 Pro typical pricing: ~$4.50 corpus-wide.
- Flash would be ~10× cheaper but lower grounding fidelity.
- The bake is hash-gated and resume-safe; an interrupt is cheap.

**Open before the paid run:**
- Curate the high-frequency unresolved-tail surfaces (`龙门近卫局` and
  similar) so the keep-rate stays high. The sample's 2/5 keep ratio is
  not representative until the entity index catches up.
- Optional post-bake quote validator (substring check against
  handbook) — small code, no spend, can land alongside the paid run.

### 2026-05-18 — Curate IS-mode reserve operators out of relations bake

**User intent:** After the PR5 re-bake left 10 reserve-operator chars unbaked
when the Flash quota expired (`char_608_acpion` → `char_617_sharp2`), the user
questioned whether the quota-stop was coincidental with task completion. The
audit revealed it wasn't (the batch driver halts on `TerminalQuotaError`, so
the 9 chars after `char_608` were never attempted) and surfaced a deeper
issue: the `char_600`–`char_607` reserve ops *did* bake but all five
non-empty results (603/604/605/606/607) are LLM fabrications — those chars
have **zero handbook content** in the KB, yet the LLM produced rows citing
non-existent `客观履历` sections with invented quotes (including 606's
plausible-looking 凯尔希/近卫/重装 voice lines). The bake log already
showed the LLM saying "the handbook is empty, I'll fall back to general AK
knowledge" before producing these rows.

**Outcome:**
- Added `_RESERVE_OPERATOR_BLOCKLIST = char_600`–`char_617` to
  `libs/kb/relations_bake.py:_select_chars`, so future bakes skip the
  IS-mode reserve-operator generics entirely.
- Deleted all 18 stale/fabricated per-char relation files under
  `kb/relations/chars/char_60?_*.jsonl` and `char_61?_*.jsonl`.
- Removed the 18 manifest entries from `kb/relations/manifest.json`.
- Re-ran `scripts.kb.build`: collated `kb/data/relations.jsonl` dropped
  from 2391 → 2330 rows. Grounding rate jumped to **100.0% (2330/2330)** —
  the 53 ungrounded rows we had post-PR5 were all reserve-op fabrications.
- Test suite (667 tests) remains green.
- Defers (still): post-bake substring-quote validator for the remaining
  Flash-baked chars whose handbooks *do* exist but whose quotes haven't
  been verified verbatim.

### 2026-05-18 — Post-bake substring quote validator (deferred from PR5)

**User intent:** PR5 added the `quote` field to the relation-bake prompt
with a contract that it be verbatim text from the labelled handbook
section, but no enforcement. The user asked to land the deferred
post-bake validator before opening the cleanup PR so we ship bake +
curation + verification as one coherent unit, catching any further
fabrications in chars whose handbooks *do* exist.

**Outcome:**
- New module `libs/kb/relations_validate.py` + CLI
  `scripts.kb.relations_validate`. Report-only by default — does not
  mutate `kb/relations/chars/*.jsonl` or the manifest.
- Logic: concatenate `profile.txt + archive.txt + voice.txt`, strip
  whitespace from both quote and handbook, check substring. Ellipsis
  (`…`, `……`, `...`, `......`) is treated as elision: a quote written
  `<A>……<B>` matches if both A and B independently appear in the
  handbook. Without this allowance ~20% of grounded rows surface as
  false-positive misses (the LLM truncates rather than fabricates).
- First-pass results on the post-curation corpus (2331 grounded rows):
  - 0 misses from empty handbooks (was 1 before extending the
    blocklist).
  - 27 misses (1.2%) from chars with real handbooks — all
    punctuation-decoration drift, not fabrication: quote-mark
    variants (`""` vs `“”` vs `「」`), attribution suffixes
    (`——干员名`), `【...】` decorative brackets, trailing comma
    instead of period. Content overlap is real in every case.
- Extended `_RESERVE_OPERATOR_BLOCKLIST` to add `char_504`–`char_507`
  (the "r-" prefix reserve family — same pattern as 600–617). Deleted
  4 stale files (1 fabricated row + 3 already-empty). Collated drops
  2330 → 2329 rows.
- 14 new unit tests under `tests/test_relations_validate.py`. Full
  suite (683 tests) green.

**Open:**
- The 27 punctuation-drift cases are a prompt-tightening concern, not
  a data-corruption one. Options: (a) add quote-mark normalization to
  the validator, (b) tighten the bake prompt to forbid decorative
  re-rendering, (c) accept as cosmetic. No action taken yet.
- Validator is report-only. A `--strip-unverified` mutating flag is
  available as a follow-up if the soft-miss count grows.

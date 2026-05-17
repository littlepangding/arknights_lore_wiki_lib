# Audit Harness — Phase 6 + Agent Ergonomics

> Plan drafted 2026-05-15, approved same day. Mirror of `~/.claude/plans/linear-gathering-quasar.md` so this stays in git history with the rest of the design docs.

> **SUPERSEDED 2026-05-16 by `docs/proposals/lore-accuracy-plan.md` rev 3.** A code review found three P1 issues that make this plan unsafe to implement as written:
> 1. The `event_stage` citation kind doesn't match the wiki's actual citation grammar — wiki citations are event-level only (`(出自：活动剧情/苦难摇篮)`, see `char_v3/char_010_chen.txt:42`), with no chapter/stage.
> 2. `event_summary` is listed as a citation target — an LLM-made wiki page would be "verified" against an LLM-made summary carrying the same hallucination, which is exactly the antipattern the rev-3 design exists to prevent. See lore-accuracy-plan.md:110 — summaries are *leads, not sources*.
> 3. The flagship `赤刃明霄陈 → char_1050_chen3` verification is nondeterministic because `resolve_operator_name` (`libs/kb/query.py:357`) merges direct names + curated aliases into one candidate list with no precedence; that name resolves to both char_010_chen (via curated alias) and char_1050_chen3 (via direct name) → `Ambiguous`.
>
> The plan is also stale against the live KB model — P-A (fact cards) and P-B (WS-0 tiered participants with `source`+`tier`+`spoke_lines` on Appearance rows) shipped before this doc was written, and the audit work has been re-specced as **P-E** in the rev-3 phasing with a stricter raw-source-only citation taxonomy (`event:<id>:stage:<NN>:line N` / `char:<id>:archive:...` / `char:<id>:voice:...` / `card:<id>:<field>`).
>
> **Implement `lore-accuracy-plan.md` P-E, not this doc.** Retained for the conversation history around the freestyle `char_010_chen` audit findings — those findings (main_6 黑蓑 omission, chen3 archive quote magnification, 水上跳板 paraphrasing) remain valid as TC-3-style acceptance tests for P-E.

## What survives, and where it lives now

| From this plan | Status | New home |
|---|---|---|
| `citations.parse` for wiki `(出自：…)` strings | **Keep**, with `event_ref` + `char_section_ref` only — **no `event_summary` kind** | Small follow-on; lives in `libs/kb/citations.py`, feeds P-E `claim_grounding` retrieval (never produces final cites) |
| `char alters` primitive (chen ↔ chen2 ↔ chen3) | **Keep** — rev 3 doesn't address operator-family cross-ref | Small `kb_query` addition; could absorb into WS-2 entity layer (P-D) |
| `event resolve <name>` | **Keep** — gap-filler, no model conflict | Small `kb_query` addition, can ship anytime |
| `appearance_summary` helper | **Drop** | `char appearances --min-tier` (P-B, shipped) already does this |
| Two-signal contract (`libs/kb/audit.py`, `kb_audit_claim`, `kb_audit_wiki`) | **Drop, replace** | `lore-accuracy-plan.md` WS-3 / P-E (6 passes: tags / xref / entity_diff / card_check / relation_check / claim_grounding) |
| Interactive skill (6 steps, 3 gates) | **Keep structure**, re-aim at P-E passes (not two signals); rename to `audit-wiki-page` per WS-5 | P-G in rev-3 phasing |
| `pov_warning` regex heuristic | **Drop** | Replaced by WS-2's evidence-bearing relation graph + `relation_check` pass |
| Dual-citation discipline (wiki cite as `claimed_source`, audit cite in rev-3 taxonomy) | **Promoted** (not in original plan, added in review) | P-E report schema |

The remainder of this doc is preserved for historical context — treat it as evidence of what was *considered and corrected*, not as a forward plan.

---

## Context

The KB build (Phases 1–5) is shipped: deterministic chunks, indexes, query CLI, baked summaries (461 events + 1937 stages), baked typed relations (1693 edges). What's missing is the **audit layer** — the original third use case from `docs/REQUIREMENTS.md:18-20` (catch missed scenes, wrong attributions, hallucinations in wiki pages).

A freestyle manual audit of `char_010_chen` against the KB exposed both the *value* (real findings: `main_6` 黑蓑 incident not cited; chen3 archive cited correctly but with quote magnification + POV flattening between 左乐 and 年) and the *friction* (had to grep-discover that `char_1050_chen3` is a separate operator; had to parse JSON inline to rank chen's appearances; no event-name→id resolver). The audit produces useful signal — but the agent has to assemble it from raw primitives every turn.

`docs/DESIGN.md:569-622` already locks the two-signal contract (Signal 1 entity-diff for omissions, Signal 2 claim-level LLM verdicts for attributions/hallucinations) and budget caps (≤30 claims, ≤15 candidates, 3 stages × 8K chars, ~150K tokens/event). `docs/PROMPTS.md:188-310` has the P3a/P3b/P4 prompts drafted. What hasn't been built is the code, and what hasn't been *designed* is the **agent-facing harness** that makes ad-hoc audits ergonomic.

This plan covers Phase 6 implementation **plus** the agent ergonomics layer the user asked for: new `kb_query` primitives that fill the gaps the freestyle session hit, a single-claim verifier CLI for interactive use, a batch driver per the locked spec, and an `audit-lore-wiki` skill mirroring the gate-heavy style of `update-lore-wiki`.

## Scope (confirmed with user)

- **Full Phase 6 + harness** — implement the locked spec end-to-end, layered with new agent primitives.
- **Interactive audit skill** — gates between LLM calls (mirrors `update-lore-wiki` SKILL.md style).
- **Out of scope:** v2 entity layer for NPCs, alter consolidation across operator families, embedding-based retrieval, automated wiki rewrites (audit is report-only).

---

## Design

### A. Agent primitives — `libs/kb/` + `scripts/kb/query.py` extensions

Gap-fillers surfaced by the freestyle session. Each is small, code-only, no LLM.

| New surface | Module | Purpose | Gap it closes |
|---|---|---|---|
| `query.resolve_event(name_or_id)` → `EventRef` | `libs/kb/query.py` | Fuzzy match event display name → event_id. Returns `Resolved \| Ambiguous \| Missing` tagged union (same pattern as `resolve_operator_name` in `libs/kb/entities.py`). | Today's flow: `event list` → JSON parse → manual lookup. |
| `query.char_alters(char_id)` → `list[CharRef]` | `libs/kb/query.py` | Find related-operator chars by lazy_pinyin or shared canonical-name root. Returns siblings (e.g. `char_010_chen` ↔ `char_1013_chen2` ↔ `char_1050_chen3`). | The chen3 archive lookup was accidental; this makes it deterministic. |
| `citations.parse(citation_str)` → `CitationRef` | `libs/kb/citations.py` (new) | Parse `(出自：活动剧情/苦难摇篮)` / `(出自：干员档案/赤刃明霄陈)` / `(出自：活动总结/多索雷斯假日)` into `{kind: event_stage \| char_section \| event_summary, target_id, sub_id}`. | Wiki has structured citations; no parser exists. |
| `citations.fetch(ref, kb_root)` → `Chunk` | `libs/kb/citations.py` | Given a parsed citation, return the source chunk (stage text / char section / event summary). Single entry point. | Today agent has to switch `--in events/chars/summaries` manually. |
| `query.appearance_summary(char_id)` → ranked list | `libs/kb/query.py` | One-shot: appearances grouped by event with max spoken_lines + sources, ranked desc. Replaces my inline `python -c` accumulator. | Repeatable agent recipe. |

CLI surface added to `scripts/kb/query.py`:
- `event resolve <name-or-id>`
- `char alters <char_id>`
- `char appearance_summary <char_id>`
- `citation resolve "<citation_str>"` — dual-mode: prints parsed ref OR fetches chunk with `--text`.

All new functions get unit tests under `tests/test_query.py` + new `tests/test_citations.py`, using the existing `tests/fixtures/mini_gamedata/` (extended with one alter fixture if needed).

### B. Audit engine — `libs/kb/audit.py` + two scripts

#### `libs/kb/audit.py` (new)

Pure-Python core, no LLM in this module — LLM calls are in the scripts.

- `extract_operator_candidates(stage_texts, alias_index)` → `set[str]` — Signal 1a, reuse `libs/kb/participants.py:match_class` logic.
- `extract_npc_candidates(stage_texts, blocklist, operator_set)` → `list[Candidate]` — Signal 1b per DESIGN.md:578-584 (length 2-6, freq ≥3, ≥2 stages, blocklist, top-20 cap).
- `parse_claims(wiki_text, tags=("剧情高光","核心剧情"))` → `list[Claim]` — Signal 2 input. Deterministic claim parser per DESIGN.md:593. Falls back to sentence-segment on `<核心剧情>` when no numbered tag present.
- `rank_stages_for_claim(claim, char_id, kb)` → `list[StageRef]` — DESIGN.md:594 logic: deterministic-edge stages first, then top-K literal-overlap, capped at 3 per claim / 8K chars total.
- `budget.estimate(...)` and `budget.enforce(...)` — single source of truth for the DESIGN.md:597-606 caps. Used by both scripts.

Tests: `tests/test_audit.py` covering candidate extraction, claim parsing, stage ranking, budget math. No LLM in tests (the LLM call is mocked).

#### `scripts/kb/audit_claim.py` (new — interactive single-claim verifier)

One-shot CLI the agent calls during the interactive skill loop:

```
.venv/bin/python -m scripts.kb.audit_claim \
  --claim "她仅凭书刀便令整座玉门瞬间断电" \
  --citation "干员档案/赤刃明霄陈" \
  [--char_id char_010_chen]   # context hint, optional
  [--llm cli --model gemini-3-flash-preview]
```

Flow:
1. `citations.parse` + `citations.fetch` → source chunk.
2. Build P3b (story claim) or P4 (char claim) prompt from `docs/PROMPTS.md`.
3. Single LLM call via existing `libs/core/llm_clients.py` dispatch.
4. Parse `<判断>` / `<证据>` / `<说明>` tags.
5. Emit JSON: `{verdict, evidence, source_chunk_ref, source_chunk_preview, model, tokens}`.

This is the building block of the interactive skill (agent verifies one claim at a time, with user reviewing each verdict).

#### `scripts/kb/audit_wiki.py` (new — batch driver per DESIGN.md:609-622)

Batch the full Signal 1 + Signal 2 pipeline. Two modes via `--target`:

- `--target arknights_lore_wiki/data/stories/<id>.txt` → story flow (DESIGN.md:609-611).
- `--target arknights_lore_wiki/data/char_v3/<file>.txt` → char flow (DESIGN.md:617-622); Signal 2 primary, Signal 1 secondary.

Flags: `--max-claims`, `--max-candidates`, `--audit-all` (off-budget), `--llm`, `--model`, `--dry-run` (skips LLM, just prints what would be called). Output: markdown report at `tmp/audit/<wiki_basename>_<timestamp>.md` with two sections — `## Possible omissions` (Signal 1) and `## Per-claim verdicts` (Signal 2).

Hash-gated manifest (`tmp/audit/manifest.json`) so re-running the same audit is cheap unless `--force`. Matches the resume-safe pattern from `kb_summarize` / `kb_relations`.

#### POV-conflict probe — explicit non-goal for v1

The chen3 archive's 左乐-vs-年 disagreement is a real failure mode but **detecting "this chunk has competing accounts the wiki collapsed"** needs LLM reasoning (literal-grep heuristics won't catch it). For v1, surface it indirectly: when Signal 2 cites a char-archive chunk that contains multiple `据X描述` / `XX的说法` markers, attach a `pov_warning: true` flag in the verdict JSON. Full POV-flattening detector deferred to a v2 follow-up.

### C. Interactive skill — `.claude/skills/audit-lore-wiki/SKILL.md` (new)

Mirrors the structure of `.claude/skills/update-lore-wiki/SKILL.md`: frontmatter + "Hard rules" + numbered "Workflow" steps + a gate before every LLM call.

Frontmatter trigger phrases: *"audit the wiki"*, *"check this char wiki"*, *"verify the claims in"*, *"audit `<wiki path>`"*.

**Hard rules** (mirroring update-lore-wiki):
- **Never call the LLM without a confirmation gate.** Each gate corresponds to one batch of P3a / P3b / P4 calls. Show the agent the budget estimate first.
- **Audit is report-only.** Never write to `arknights_lore_wiki/`. Reports go to `tmp/audit/` (gitignored).
- **Surface malformed LLM output** — don't silently skip; `query_llm_validated` retries once, then escalates.
- **One report per wiki page**, named `<wiki_basename>_<timestamp>.md` so multiple audits don't clobber.

**Workflow (6 steps):**

1. **Identify target.** Resolve `<wiki_path>` (char_v3 vs stories) → fetch char_id / event_id. Pre-flight: confirm wiki file exists, `kb_summaries/events/<id>.md` exists (else hint to run `kb_summarize` first). If the target is a char with known alters (via new `char alters`), surface them so the user knows which to include.

2. **Pre-audit gap scan (no LLM).** Run `char appearance_summary` (chars) or `event_to_chars` (stories) and diff against the wiki's `<相关活动>` / `<关键人物>` block. Show the user the gap list — this is what my freestyle audit produced. **GATE 1** — user confirms which gaps to deep-dive vs ignore (some omissions are curatorial choices, not bugs).

3. **Signal 1 batch (LLM).** Run `kb_audit_wiki --signal 1 --target <path> --dry-run` to show candidates + token estimate. **GATE 2** — user approves spend. Then run without `--dry-run`. Emit omission verdicts to the report.

4. **Claim parse + relevance scoring (no LLM).** Parse `<剧情高光>` / `<核心剧情>` claims; for each, compute citation + ranked stage refs via `audit.rank_stages_for_claim`. **GATE 3** — user reviews the claim list and the planned stage-context for each; can drop claims or override stage picks.

5. **Signal 2 batch (LLM).** For each approved claim, call `kb_audit_claim` (interactive flow: one call at a time, agent shows verdict, user marks 有依据/无依据/不确定 reviewed). Alternative: bulk via `kb_audit_wiki --signal 2` if user prefers no per-claim pause. Emit per-claim verdicts to the report.

6. **Synthesize + present.** Merge both signal outputs into the final markdown report. Show the user a summary: `N omissions flagged, M claims unsupported, K POV warnings`. If the user wants to regenerate the wiki page based on findings, hand off to `update-lore-wiki` skill (don't auto-rewrite).

### D. Documentation

- **`docs/AGENTS_GUIDE.md`** — append a new section "Audit recipes" with three worked examples: (i) single-claim verification via `kb_audit_claim`; (ii) char wiki appearance gap scan (the pattern from the freestyle session); (iii) full skill invocation. Cross-link to PROMPTS.md and the audit skill.
- **`docs/DESIGN.md`** — append a short "Phase 6 ergonomics layer" subsection at the end of the audit section pointing to `libs/kb/citations.py`, `libs/kb/audit.py`, and the new `kb_query` subcommands. Mark Phase 6 status in `docs/README.md` (line 31) as ✅.
- **`docs/DECISIONS.md`** — append a decision entry covering: (i) split into single-claim CLI + batch driver, (ii) interactive-skill-with-gates over batch-then-review, (iii) POV detection deferred to v2.

---

## Critical files

```
arknights_lore_wiki_lib/
  libs/kb/
    audit.py                          # NEW — Signal 1+2 core logic, no LLM
    citations.py                      # NEW — wiki citation parser + fetcher
    query.py                          # MODIFY — add resolve_event, char_alters, appearance_summary
  scripts/
    kb_query.py                       # MODIFY — wire new subcommands
    kb_audit_claim.py                 # NEW — single-claim verifier (interactive)
    kb_audit_wiki.py                  # NEW — batch driver (DESIGN.md:609-622)
  tests/
    test_audit.py                     # NEW — Signal 1+2 unit tests, LLM mocked
    test_citations.py                 # NEW — parser + fetcher
    test_query.py                     # MODIFY — coverage for new primitives
  .claude/skills/audit-lore-wiki/
    SKILL.md                          # NEW — interactive workflow, 6 steps + gates
  .agents/skills/audit-lore-wiki/
    SKILL.md                          # NEW — symlink or duplicate of above
  docs/
    AGENTS_GUIDE.md                   # MODIFY — append "Audit recipes" section
    DESIGN.md                         # MODIFY — append ergonomics-layer subsection
    DECISIONS.md                      # MODIFY — append rationale entries
    README.md                         # MODIFY — flip Phase 6 status to ✅
```

### Existing functions / utilities to reuse (don't duplicate)

- `libs/core/bases.py` — `query_llm_validated`, `validate_and_rebuild`, tag schema, retry+escalation. The audit scripts MUST go through `query_llm_validated` for LLM dispatch; bypassing it would lose the retry + tag-validation contract used by the rest of the pipeline.
- `libs/core/llm_clients.py` — backend dispatch (`cli` / `gai` / `claude`). Already supports `--llm` / `--model` override.
- `libs/kb/participants.py` — `match_class` (canonical / appellation / curated_alias / fuzzy). Reused for Signal 1 operator extraction.
- `libs/kb/entities.py` — `resolve_operator_name`, tagged-union pattern. Mirror for `resolve_event` and `char_alters`.
- `libs/kb/query.py` — existing `appearances`, `summary event`, `event stage`, `grep_text`. Audit calls these rather than re-reading files.
- `libs/kb/paths.py` — `source_family`, `get_char_file_name`. Used by audit for path resolution.
- `kb_summaries/` baked artifacts — Signal 2 first checks the summary chunk before paying to re-grep the raw text.
- `kb_relations/` baked edges — `audit.rank_stages_for_claim` uses these as the deterministic-edge prior.

### Existing prompts to use as-is

- `docs/PROMPTS.md` lines 188-273 — P3a (omission verdict), P3b (story claim verdict).
- `docs/PROMPTS.md` lines 277-310 — P4 (char wiki claim verdict).

The audit scripts wire these prompts into `query_llm_validated`; no new prompt authoring in this plan.

---

## Verification

End-to-end test target: re-run the freestyle audit findings against `char_010_chen` and confirm the harness reproduces them automatically.

1. **Primitives smoke test.**
   ```
   .venv/bin/python -m scripts.kb.query event resolve 苦难摇篮          # → main_7
   .venv/bin/python -m scripts.kb.query char alters char_010_chen       # → [char_1013_chen2, char_1050_chen3]
   .venv/bin/python -m scripts.kb.query citation resolve "干员档案/赤刃明霄陈" --text
                                                                         # → fetches char_1050_chen3 archive
   .venv/bin/python -m scripts.kb.query char appearance_summary char_010_chen
                                                                         # → ranked list reproducing the gap audit
   ```
2. **Single-claim verifier.** Run `kb_audit_claim` on the three claims from the freestyle session:
   - Claim *"她仅凭书刀便令整座玉门瞬间断电"* + citation *"干员档案/赤刃明霄陈"* → expect 有依据 + chunk preview matching the chen3 archive paragraph.
   - Claim *"陈在罗德岛因过度劳累（帮博士整理大量文件）而晕倒"* + citation *"活动总结/此地之外"* → expect 有依据 with verbatim line.
   - Claim *"林雨霞制造的'水上跳板'配合"* + citation *"活动总结/多索雷斯假日"* → expect 无依据 or 不确定 (source says 玻璃化沙之能).
3. **Batch driver.** Run `kb_audit_wiki --target arknights_lore_wiki/data/char_v3/char_010_chen.txt --dry-run` → check budget estimate is well under caps and claim list matches the wiki's `<剧情高光>` count. Then a real run produces a report at `tmp/audit/char_010_chen_<ts>.md` with both signal sections populated.
4. **Skill rehearsal.** Invoke the `audit-lore-wiki` skill on `char_010_chen`; walk through all 6 gates as a user; confirm the report includes the `main_6` 黑蓑 omission, the chen3 quote-magnification verdict (with `pov_warning: true`), and the 水上跳板 paraphrasing flag.
5. **Tests.**
   ```
   .venv/bin/python -m pytest tests/test_audit.py tests/test_citations.py tests/test_query.py -v
   ```
   All new + existing tests pass. The 132 existing tests remain green.

---

## Out of scope

- **NPC entity layer** (`entities/<entity_id>/`) — v2, per DESIGN.md:20.
- **Alter consolidation** (presenting char_010_chen + char_1013_chen2 + char_1050_chen3 as one logical "陈" record). Primitive `char alters` just *lists* them; no merging.
- **POV-flattening detector** — only surfaced as `pov_warning: true` flag in v1; full detection is v2.
- **Auto-rewriting wiki pages** based on findings — explicitly report-only.
- **Embedding-based stage ranking** for Signal 2 — DESIGN.md:594 says literal-overlap top-K, that stands.
- **CI integration** of audit runs — manual invocation only, matching `update-lore-wiki`.

---

## Rollout

Three commits / PRs, each independently shippable:

1. **`kb-primitives`** — A only. Lands new `kb_query` subcommands + `citations.py`. Tests pass. Immediately useful: my freestyle session's friction is gone.
2. **`kb-audit-engine`** — B only. Adds `libs/kb/audit.py` + both scripts. Builds on (1). Can be exercised manually without the skill.
3. **`kb-audit-skill`** — C + D. Adds the SKILL.md + AGENTS_GUIDE recipes + DECISIONS entries + README status flip. Closes Phase 6.

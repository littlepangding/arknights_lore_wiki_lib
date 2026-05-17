# Codex Review 09 — KB Audit and Exploration Fit

Date: 2026-05-17

Scope reviewed:

- `docs/REQUIREMENTS.md`
- `docs/DESIGN.md`
- `docs/AGENTS_GUIDE.md`
- `docs/PROMPTS.md`
- `docs/V2_ENTITY_PLAN.md`
- `.agents/skills/update-lore-wiki/SKILL.md`
- `libs/kb/*`
- `scripts/kb/*`
- live KB health / query behavior on the local built corpus

This review checks the current KB design and implementation against two
expected use cases:

1. Audit wiki pages generated during each update.
2. Support freestyle Arknights lore questions by letting an agent use
   summary-level indexes to discover relevant original text, then answer from
   grounded source material.

## Bottom line

The KB has the right architectural spine, but it is not yet the product the
use cases imply.

What is strong:

- raw stage chunks and character sections are deterministic and rebuildable
- event and stage summaries are fully baked and fresh
- health checks expose staleness
- source packs are a good evidence-boundary primitive
- claim auditing correctly rechecks LLM evidence quotes against the frozen pack

What is weak:

- full generated-page auditing is only implemented for `char_v3` pages, not
  story pages
- the update skill does not use the KB audit layer as a normal gate
- query commands can dump thousands of lines into the agent context
- entity resolution now mixes strong identities with summary/wiki-derived
  weak identities without enough UX separation
- summary-derived indexes are being treated as navigation truth before their
  quality is audited
- relations are navigation-only but are easy to overread as grounded facts
- docs are stale in ways that matter because the docs are part of the agent
  interface

My high-level read: the implementation is a good corpus warehouse and a
promising audit substrate. It is not yet a disciplined research assistant.
The next work should focus less on adding data and more on bounded,
ranked, provenance-aware exploration paths.

## Current measured state

`scripts.kb.health` reports:

- events: `461`
- stages: `1937`
- chars: `444`
- event summaries: `461`
- stage summaries: `1937`
- entities: `3344`
- cooccurrence rows: `17693`
- typed relation rows: `1693`
- char relation files: `444`
- stale event summaries: none
- stale char relations: none

Entity mix from the loaded KB:

- `444` operators
- `1` curated non-operator/protagonist
- `474` wiki-auto-seeded NPCs
- `2425` unknown entities auto-seeded from summary `<关键人物>` names

That mix matters. Most non-operator entity surface area is currently
discovered or generated, not curated.

## What is well designed

### 1. The raw/summaries split is the right core model

`REQUIREMENTS.md` says the build contract is raw game data, while generated
wiki pages are audit targets rather than query inputs. That is the correct
trust boundary.

Summaries should be an index, not evidence. Raw chunks and character dossier
sections should remain the source of truth.

### 2. The source-pack boundary is excellent

`libs/kb/source_pack.py` is the strongest part of the system. It builds a
deterministic evidence bundle for a claim:

- parsed citation hints
- ranked candidate stages
- handbook sections
- deterministic card
- relation hints
- unresolved references

The LLM step in `libs/kb/audit_claim.py` then judges only against that pack,
and the returned evidence quote is rechecked against the pack text. This is
exactly the right pattern for grounded auditing.

The limitation is that this primitive is claim-centric and mostly
operator-centric. It is not yet a general "answer this lore question" retrieval
workflow.

### 3. Participant tiers are the right semantic distinction

The `speaker / named / mentioned` split in `libs/kb/participants.py` is
important. It prevents the system from pretending every substring hit is an
appearance.

For audit and Q/A, "speaker" and "named in narration" should be surfaced
differently from "mentioned once." That distinction should become more visible
in the CLI defaults and output summaries.

### 4. The health and manifest story is solid

The KB can tell an agent whether the deterministic build, summary bake, and
relation bake are present and fresh. That is essential for update workflows.

This is a good foundation for future audit gating.

## Findings

### 1. Story-page audit is still mostly design, not implementation

The original success criteria include auditing freshly generated story
summaries for scenes/entities present in raw text but missing from the summary.

The implemented audit CLI is explicitly a char-wiki audit:

- `scripts/kb/audit_wiki.py` expects `--target` to point at a `char_v3` page.
- `libs/kb/audit_wiki.py` parses char wiki tags and char page sections.
- `docs/PROMPTS.md` still describes story-summary audit prompts, but the
  production command does not expose a story-target flow.

That means use case 1 is only partially covered:

- char pages: supported, though not fully integrated into update flow
- story pages: not production-supported

This is the biggest mismatch against the expectation "audit the wiki pages
generated each time."

Recommendation:

- add a real story audit command, either:
  - `scripts.kb.audit_story --target data/stories/<event_id>.txt`, or
  - `scripts.kb.audit_wiki --target ... --kind story`
- implement the two signals already described in the docs:
  - omission candidates from raw participant/entity coverage vs summary tags
  - claim grounding against selected raw stages
- wire this into `update-lore-wiki` after story generation and before compile

### 2. The update skill does not use the KB as an audit gate

`.agents/skills/update-lore-wiki/SKILL.md` validates generated files for tag
parse correctness. That catches malformed output, not lore correctness.

The skill does not currently say:

- rebuild KB after pulling game data
- bake/update summaries if needed
- audit newly generated story pages
- audit newly generated or touched char pages
- stop or ask the user when unsupported claims are found

So the KB audit layer is an optional tool beside the update pipeline, not a
normal safety gate inside it.

Recommendation:

- add a post-generation audit phase to the skill
- make it hash-gated and budgeted, like the current char audit
- define practical thresholds:
  - parse failures: block
  - unresolved citations: warn
  - unsupported grounded claims: block or require user approval
  - omission candidates: warn by default, block if severity is high

### 3. Agent-facing query output is too large and too raw

The current CLI is described as agent-oriented, but real commands can flood
context:

- `kb_query grep 特蕾西娅 --in events` prints about `21722` lines
- `kb_query char appearances 陈 --source all --min-tier named` prints about
  `5321` lines
- `kb_query entity appearances ent_90a323` prints about `839` lines

This is not a usable exploration interface for an LLM agent. It forces the
agent to do ranking, grouping, truncation, and interpretation in its own
context window.

The current primitives are good low-level APIs, but the agent needs a compact
"map first, drill later" workflow:

1. resolve the name
2. show top relevant events with counts and reasons
3. show top relevant stages inside an event
4. fetch raw text only for selected stages

Recommendation:

- add `--limit` to `grep`, `char appearances`, and `entity appearances`
- add `--group event` / `--group stage`
- add count-only and compact modes
- add ranked summary search:
  - `kb_query search summaries <text>`
  - `kb_query search entity <name> --group event`
- make default outputs compact; require `--all` for full dumps

### 4. Entity resolution mixes confidence tiers too freely

The entity layer is trying to solve a real gap: operators are only a small
part of Arknights lore, and freestyle questions often mention NPCs, factions,
titles, or places.

But the current implementation merges very different trust levels:

- operator rows from `character_table`
- curated rows from `entities_curated.jsonl`
- NPC rows auto-seeded from generated wiki pages
- unknown rows auto-seeded from LLM summary `<关键人物>` names

That is useful for recall, but risky for truth. A summary-discovered unknown
should not feel like the same class of object as a playable operator or a
hand-curated NPC.

This also blurs the original contract that generated wiki files are audit
targets, not query-layer sources. Auto-seeding entities from
`data/char_v3/extended_char_*.txt` may be useful as optional enrichment, but it
is circular for auditing unless clearly marked and excluded from grounding.

Recommendation:

- expose confidence/source tier in every resolver and appearance result
- keep discovered names in a separate "candidate entity" namespace or require
  `--include-discovered`
- default `min_event_count` for discovered summary names to at least `2`
- treat `auto_from_wiki` as navigation-only in audit contexts
- expand hand-curated `entities_curated.jsonl` for major non-operators and
  organizations instead of relying on discovered names

### 5. There is a concrete alias-normalization bug

Example from the current KB:

- `特蕾西娅` resolves
- `魔王;殿下;预言家` resolves as one alias string
- `殿下` does not resolve

The cause is in `build_extended_char_entities`: `<其他名称>` is split by
lines only, not by semicolon/list punctuation.

This is exactly the kind of issue that will make freestyle Q/A feel flaky:
the entity exists, but common aliases fail.

Recommendation:

- normalize aliases with a shared helper:
  - split on `;`, `；`, `、`, `,`, `，`, `/`
  - strip whitespace and trailing punctuation
  - drop empty aliases
  - record alias collisions instead of silently hiding them
- add regression tests using `特蕾西娅 / 殿下`

### 6. Summary-derived indexes need quality controls

Summaries are currently doing double duty:

- navigation summaries for agents
- source of `<关键人物>` edges
- source of unknown entity auto-seeding

That is powerful, but it means a bad summary can create bad index edges.
Hash-gating proves freshness, not correctness.

Recommendation:

- add a summary QA report:
  - unresolved `<关键人物>` count by event
  - suspicious one-off unknown names
  - punctuation-ending names like `博士。`
  - role phrases like `罗德岛干员`
  - summary key characters with no raw participant support
- sample-audit stage summaries against raw text
- treat summary edges as navigation hints unless corroborated by participant
  or raw-text evidence

### 7. Relations are navigation-only but look like facts

The docs correctly say current typed relations have no quote/evidence field
and should be used as navigation only.

The risk is downstream behavior: an agent answering a relationship question
may see a typed relation row and treat it as grounded truth.

Recommendation:

- add evidence fields to relation bake rows:
  - source section
  - exact quote
  - line or paragraph location
  - confidence/verdict
- until then, make CLI output visibly label relation rows as
  `navigation_only: true`
- require source-pack follow-up before using a relation in final Q/A answers

### 8. The unified name resolver exists in code but not as a first-class CLI

`libs.kb.query.resolve_name` is the right conceptual entry point: it resolves
operators, entity ids, aliases, wiki stems, and non-operator entities.

But the CLI still exposes separate `char resolve` and `entity resolve`
commands. `entity resolve ent_90a323` currently fails, even though
`resolve_name` can handle direct entity ids.

Recommendation:

- add `kb_query name resolve <name_or_id>`
- make source-pack and audit commands accept `name_or_id`, not only `char_id`
- gradually route downstream tools through the unified resolver

### 9. One-character Chinese names remain dangerous in default views

The participant tier model knows this problem exists. `safe_appearances` is a
good mitigation.

But default appearance commands still make it easy to overread weak hits. For
example, a one-character operator name like `陈` produces many rows at
`named` tier because summary promotion and single-character matching interact.

Recommendation:

- make `safe_appearances` the documented default for audit/Q/A
- make raw `appearances` visibly expert-mode
- separate "speaks", "appears/named", and "mentioned" in compact output
- show warnings in grouped output, not only per-row

### 10. Docs drift is now a functional bug

The docs are part of the agent interface. Current drift includes:

- `docs/AGENTS_GUIDE.md` still says the KB is not built yet
- `docs/PROMPTS.md` says prompts have not been run yet
- `docs/DESIGN.md` still describes old `inferred | both` APIs in places,
  while code uses `participant | summary | all`
- some docs imply curated non-operator coverage that does not exist yet

This matters because a future agent will read docs before code and may follow
obsolete instructions.

Recommendation:

- make `AGENTS_GUIDE.md` the current operational contract
- move obsolete design sections into "historical" notes
- keep `DESIGN.md` aligned with the shipped CLI/API
- add a short "current capabilities matrix" for audit and Q/A

## Design thinking

### Principle 1: Separate evidence from leads

The KB should expose at least three trust classes:

1. Ground truth:
   - raw stage text
   - raw character dossier text
   - deterministic game-data fields
2. Navigation leads:
   - LLM summaries
   - summary `<关键人物>` edges
   - relation bake rows without quotes
   - cooccurrence
3. Generated/audit-target material:
   - published wiki story pages
   - published wiki character pages
   - auto-seeded entities from those pages

Agents should be allowed to use leads to find evidence. They should not use
leads as final evidence unless another step grounds them in raw text.

### Principle 2: Retrieval should be progressive

The expected Q/A flow is not:

1. grep everything
2. read thousands of lines
3. answer

It should be:

1. resolve names/entities
2. inspect ranked event-level candidates
3. inspect ranked stage-level candidates
4. read selected raw chunks
5. answer with source references and uncertainty

The current KB has steps 1, 3, and 4 as low-level pieces. It lacks the compact
ranking and grouping layer that makes the workflow reliable for agents.

### Principle 3: Audit should be part of the update pipeline

An audit layer that exists but is not run during updates will be forgotten.

The update skill already has human gates for cost and candidate selection.
The KB audit should become another normal gate:

- cheap deterministic pass first
- dry-run LLM estimate second
- user approval for paid claim grounding
- report saved under `tmp/audit/`
- compile/commit only after the user accepts the report

### Principle 4: Summary quality is index quality

Because summaries feed `<关键人物>` edges and discovered entities, summary
quality directly affects retrieval. Summary bakes need their own QA, even if
they are not final evidence.

This is especially important for non-operators, because summaries are one of
the only current ways those names become discoverable.

### Principle 5: Entity extraction should precede raw grep

Full-text grep must always remain available, but it should not be the default
first discovery step. The desired retrieval order is:

1. resolve names / aliases
2. search structured entity and concept mention indexes
3. grep summaries
4. grep original text as fallback or recall audit
5. read original text for grounding

This implies a change to future summarization and audit harness design. While
the LLM is already reading a stage or event for summarization, it should also
emit a structured mention list:

- characters / NPCs
- organizations / factions
- locations
- titles / identities
- important artifacts
- controlled lore concepts

Each mention should include surface form, proposed canonical name, type,
confidence, and ideally a source-local quote that can be checked against the
chunk. These mention lists become the high-precision search layer. They do not
replace raw grep; they make raw grep a fallback, disagreement checker, and
index-quality audit tool.

The agent should compare layers:

- entity/summary hit + raw support: strong candidate
- entity/summary hit but no raw support: possible abstraction or hallucination
- raw hit but no entity/summary hit: extraction gap or incidental mention
- no hits: likely absent or wrong alias

## Recommended roadmap

### P0 — Make current KB safe for agents

1. Add compact, bounded query modes:
   - `grep --limit --group event --count`
   - `char appearances --group event --limit`
   - `entity appearances --group event --limit`
   - `summary search <query> --limit`
2. Add `kb_query name resolve <name_or_id>`.
3. Fix alias normalization for generated/wiki NPC aliases.
4. Update `AGENTS_GUIDE.md` and `PROMPTS.md` so they match reality.
5. Label relation rows and discovered entities as navigation-only / low
   confidence in CLI output.

### P1 — Make generated-page audit real

1. Implement story-summary audit.
2. Wire story and char audits into `update-lore-wiki`.
3. Add budget/failure policy to the skill.
4. Save audit reports in a predictable location and link them from the update
   run summary.

### P2 — Improve non-operator grounding

1. Expand curated entity coverage for major NPCs, factions, places, and titles.
2. Add evidence quotes to relation bake rows.
3. Extend source packs to non-operator entity tiers.
4. Add curated dossiers only where raw game data lacks an equivalent section.

### P3 — Add retrieval evaluation

Create a small golden suite of questions and expected retrieval behavior:

- `司辰在哪些活动里出现过？`
- `特蕾西娅 / 殿下` alias resolution
- `罗德岛` organization resolution
- `陈` appearance ranking without one-character noise
- one story-summary omission audit
- one relation question requiring raw evidence

The goal is not to freeze answers forever. The goal is to catch regressions in
agent usability.

## Final assessment

The KB is close to being very useful, but the next step is not "more KB data."
The next step is better interfaces and stricter provenance.

For auditing, make the KB unavoidable in the update flow.

For freestyle Q/A, make the KB answer the agent's first three questions:

1. What could this name mean?
2. Where should I look first?
3. Which raw text proves or disproves the claim?

Once those paths are compact and trustworthy, the existing raw chunks,
summaries, and source-pack machinery can support the use cases well.

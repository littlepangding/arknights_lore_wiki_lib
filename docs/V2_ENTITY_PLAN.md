# V2 Entity & Grounding Layer

> Status: in-progress, branch `v2-entity-layer`. Tracks the gap between
> playable operators and the long tail of named entities (NPCs with
> wiki pages, NPCs with stage appearances only, free-form names from
> agent queries). Locks the design before implementation; see
> `docs/DECISIONS.md` for the rationale entries written as commits land.

## Why

Phase 6 (audit harness) shipped against operators only. Three failure
modes drove this plan:

1. **NPC wiki pages bypass claim grounding.** 485 `extended_char_*`
   pages exist in `arknights_lore_wiki/data/char_v3/`. None of them have
   a `kb/data/chars/<id>/` directory (no game-data row), so the audit
   harness's `relation_navigation` pass short-circuits via the synthetic
   `no_relation_bake_for_npc` info finding
   (`libs/kb/audit_wiki.py:682-689`) and Signal-2 source packs have no
   handbook anchor.

2. **Discovered NPCs leak through unfiltered.** `<关键人物>` names that
   fail alias resolution become `entity_type="unknown"` rows via
   `build_auto_seeded_entities` (`libs/kb/entities.py:261-296`) with no
   noise-floor gating. A one-off name in a single summary surfaces the
   same as a recurring NPC across multiple events.

3. **Free-form name input is unsupported.** The audit + query CLIs all
   take ids. An agent asking "what do we know about 年?" has no entry
   point — they must first know the entity id.

## Four entity tiers

The asymmetry is not "operator vs NPC." It's four tiers with different
artifact availability:

| Tier | Identifier today | Wiki page? | Game-data row? | Stage appearances? | Curated dossier? |
|---|---|---|---|---|---|
| **A. Operator** | `char_010_chen` | yes | yes | yes (speaker etc.) | n/a — handbook is the dossier |
| **B. Curated NPC** | `ent_<6hex>` (curated) | sometimes (`extended_char_*`) | no | yes | sometimes (`kb/curated/chars/<ent_*>/`) |
| **C. Wiki-only NPC** | `extended_char_*` filename | yes | no | yes | no |
| **D. Discovered name** | `ent_<6hex>` (auto-seed) or none | no | no | yes (via `<关键人物>`) | no |

What's shipped vs missing per tier:

| Capability | A | B | C | D |
|---|---|---|---|---|
| Entity row in `entities.jsonl` | ✅ | ✅ | ❌ | ⚠️ no noise floor |
| Name resolver hits it | ✅ | ✅ | ❌ (stem ≠ alias) | ⚠️ noisy |
| `entity_appearances` index | ✅ via `char_to_events` | ✅ | ❌ | ✅ |
| `source_pack` populated | ✅ handbook + relations + stages | ⚠️ curated only, no appearances merge | ❌ empty | ❌ empty |
| Audit harness reaches LLM grounding | ✅ | ❌ (early-return) | ❌ (early-return) | n/a |

## Design

Unify all four behind one resolver and one source-pack builder,
parameterized on what artifacts exist. No new tier-specific scripts.

### Commit 1 — Entity registry expansion + name resolver

**New entity sources:**

1. **Tier C auto-seed** — `libs/kb/entities.py:build_extended_char_entities`.
   Walk `<lore_wiki_path>/data/char_v3/extended_char_*.txt`; parse
   `<ID>` / `<名称>` / `<其他名称>` / `<相关角色>`. Emit one row per
   page with `entity_type="npc"`, `source="auto_from_wiki"`,
   `wiki_stem=extended_char_*` field added to the row, `ent_<6hex>` id
   derived from the canonical name (so a future hand-curation of the
   same name collapses cleanly).

2. **Tier D noise floor** — `build_auto_seeded_entities` gains a
   `min_event_count` threshold (default 2). Names below threshold drop
   silently. The build report counts what was filtered so the curator
   can audit the floor.

**New index:** `kb/data/indexes/name_to_entity_id.json` — flat alias
→ `ent_*` (or `char_*` for operators) map. Built from every entity
row's `name` + `aliases` + (for tier C) wiki-stem-as-alias. Single
source of truth for the unified resolver.

**Unified resolver:** `libs/kb/query.py:resolve_name(kb, s)` returning
`Resolved(entity_id) | Ambiguous([entity_id, ...]) | Discovered(entity_id, low_confidence=True) | Missing`.
Match order: exact alias → wiki stem → case-insensitive alias → fuzzy
(rapidfuzz, threshold tuned against fixtures). Operator path delegates
to the existing `resolve_operator_name`; non-operator path delegates
to `resolve_entity`. This is the single name-in entry point all
downstream code should call.

**Tests:** `tests/test_entities.py` (extend) covers the new tier-C
builder, noise-floor gating, wiki-stem-as-alias. New `tests/test_resolve_name.py`
covers all match classes + ambiguity + the operator/non-operator
delegation. Fixtures gain one `extended_char_*.txt` stub + one
single-event discovered name (filtered) + one multi-event discovered
name (kept).

### Commit 2 — Unified source-pack builder

Refactor `libs/kb/source_pack.py:build_source_pack` to dispatch on
tier:

```
build_source_pack(claim, entity_ref, ...)
  → Tier A: handbook sections + relations + ranked stages   (today's path)
  → Tier B: curated dossier + appearances + summary excerpts + ranked stages
  → Tier C: wiki sections + appearances + summary excerpts + ranked stages
  → Tier D: appearances + summary excerpts + ranked stages
```

Envelope change: `handbook: tuple[HandbookSection, ...]` becomes
`dossier: Dossier` where:

```
@dataclass(frozen=True)
class Dossier:
    kind: Literal["handbook", "curated", "wiki_only", "appearances_only"]
    sections: tuple[DossierSection, ...]   # name + text + source_label
    appearances: tuple[AppearanceRef, ...] # event_id + stage_idx hits
    summary_excerpts: tuple[SummaryExcerpt, ...]  # event_id + line range
```

The audit prompt template branches on `dossier.kind`; operators get
the same prompt P4 they get today (because `kind="handbook"` matches
the existing variable surface). Tiers B/C/D get P4-NPC (commit 3).

**Tests:** `tests/test_source_pack.py` (extend) parametrizes one
fixture per tier; asserts the pack envelope is populated. Existing
tier-A tests stay byte-identical (regression check).

### Commit 3 — Two CLI surfaces + audit dispatch fix

**`scripts/kb/lookup.py` (new)** — `kb.lookup <name-or-id>` dumps the
source pack as JSON (default) or markdown (`--md`). No LLM. Read-path
entry point for agent / curator inspection of any tier. On `Ambiguous`,
prints all candidates with one-line hints and exits 2.

**`scripts/kb/audit_claim.py` (modify)** — adds `--name <freeform>`
alongside the existing `--citation` / `--char_id` modes. Resolver
runs first; ambiguity blocks (same exit-2 convention). Otherwise:
build pack → P4 (operator) or P4-NPC (tiers B/C/D) → verdict JSON.

**`libs/kb/audit_wiki.py` (modify)** — lift the
`no_relation_bake_for_npc` early-return at line 682-689. Replace with
two granular info findings: `no_handbook` (always emitted for tiers
B/C/D, marking the diminished context by design) and
`no_relations_bake` (emitted only when the bake genuinely hasn't run).
The rest of `relation_navigation` proceeds against the entity's
appearances + curated dossier + wiki `<相关角色>` block.

**`scripts/kb/query.py` (modify)** — every subcommand that accepts a
`char_id` accepts a name. Internal lookup goes through `resolve_name`.
On `Ambiguous`, print candidates and exit 2.

**`docs/PROMPTS.md`** — add P4-NPC variant branching on
`dossier.kind`. Operator P4 stays untouched.

**`docs/DECISIONS.md`** — log the four-tier model + "unify behind one
resolver, one pack."

**`docs/AGENTS_GUIDE.md`** — append "Free-form name lookups" recipe.

## Critical files

```
arknights_lore_wiki_lib/
  libs/kb/
    entities.py                       # + build_extended_char_entities, + noise floor
    query.py                          # + resolve_name (unified entry point)
    source_pack.py                    # tier-aware build, Dossier envelope
    audit_wiki.py                     # lift early-return, granular findings
    indexer.py                        # build name_to_entity_id index
  scripts/kb/
    lookup.py                         # NEW — kb.lookup CLI
    audit_claim.py                    # + --name mode
    query.py                          # + accept names everywhere
    build.py                          # + extended_char_* seed, threshold passthrough
  tests/
    test_entities.py                  # + tier-C seed, noise floor
    test_resolve_name.py              # NEW — unified resolver
    test_source_pack.py               # + tier B/C/D parametrize
    test_lookup_cli.py                # NEW — kb.lookup smoke
    fixtures/mini_gamedata/...        # + extended_char_*.txt fixture
  docs/
    V2_ENTITY_PLAN.md                 # THIS FILE
    PROMPTS.md                        # + P4-NPC
    DECISIONS.md                      # + four-tier model entry
    AGENTS_GUIDE.md                   # + free-form name recipe
```

## Verification

1. **Tier-A regression** — run `kb.audit_wiki --target
   arknights_lore_wiki/data/char_v3/char_010_chen.txt --dry-run` before
   and after each commit; diff the report. Operators must remain
   byte-identical.

2. **Tier-C end-to-end** — pick a rich NPC page with many appearances
   (e.g. `extended_char_zuo_jia.txt` — 76 lines, 9 `<相关角色>` entries).
   After commit 3: `kb.audit_wiki --target` produces real Signal-2
   verdicts instead of bailing at the early-return.

3. **Tier-D round-trip** — `kb.lookup 年` returns a populated pack
   (assuming `年` appears in ≥2 event summaries); `kb.audit_claim
   --name 年 --claim "<something>"` produces a verdict.

4. **Ambiguity surfaces** — `kb.lookup 陈` exits 2 with candidates
   listed (`char_010_chen`, `char_1013_chen2`, `char_1050_chen3` +
   any matching NPCs).

5. **Noise floor** — `entities.jsonl` row count for `entity_type ∈
   {npc, unknown}` drops between before/after; one-mention names are
   gone. Build report's `filtered_below_floor` count is non-zero.

6. **Tests** — current 566 → ~600. All green.

## Out of scope (deferred)

- **LLM-baked NPC relations** — no handbook to ground a bake against.
  A future bake would reuse stage appearances as input; that's a
  different prompt + cost profile.
- **Alter consolidation** — chen / chen2 / chen3 as one logical record.
  The plan exposes `char_alters()` already; merging them is v3.
- **Interactive disambiguation** — CLIs fail fast with candidates. The
  calling skill or agent picks. No interactive REPL.
- **Embedding-based name resolution** — literal + fuzzy is the v2
  floor. Embeddings are a v3 lever if recall proves insufficient.
- **POV-flattening detector** — orthogonal; tracked separately under
  Phase 6 v2 follow-ups.

## Rollout

One branch (`v2-entity-layer`), three commits in order. Each commit
leaves the tree green and the existing operator audit byte-identical
against a reference report. After commit 3, merge as one PR — the
commits are too tightly coupled to ship independently.

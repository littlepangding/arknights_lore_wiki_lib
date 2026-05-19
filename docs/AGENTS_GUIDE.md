# Agent's Guide to the Arknights Knowledge Base

> Read this when you've been asked to do **lore Q/A**, **audit a wiki update**, or **audit an existing wiki page**. If your task is to *generate* new wiki content (not audit it), use the `update-lore-wiki` skill instead — that's a different flow.

> Status: **shipped, v1**. The KB is built and populated (461 events, 1937 stages, 444 operator records, 461 event summaries, 1937 stage summaries, 3344 entities across four tiers, 1693 LLM-baked typed relations). `scripts/kb/build.py` rebuilds the raw layer in seconds; the summary + relation bakes are resume-safe via hash-gated manifests. Audit harness covers char-wiki pages today; story-wiki page audit is on the roadmap.

## Capabilities at a glance

| Capability | Command | Status |
|---|---|---|
| Resolve any name / id (operators + curated NPCs + auto-seeded) | `kb.lookup <name_or_id>` or `kb.query entity resolve <name>` | ✅ |
| Read a baked event summary | `kb.query summary event <event_id>` | ✅ |
| Ranked search across baked summaries | `kb.query summary search "<text>" [--limit N]` | ✅ |
| Bounded substring grep | `kb.query grep "<text>" [--limit N] [--group event] [--count]` | ✅ |
| Char appearances (audit-safe default) | `kb.query char safe_appearances <name_or_id>` | ✅ |
| Char appearances (raw / expert) | `kb.query char appearances <name_or_id> [--allow-short]` | ✅, prints stderr warning for 1-CJK names |
| Operator deterministic fact card | `kb.query char card <char_id>` | ✅ |
| Operator family (base + alters) | `kb.query char alters <char_id>` | ✅ |
| Co-occurrence (deterministic) | `kb.query relations cooccur for <char_id>` | ✅ |
| Typed relations (LLM-baked, **navigation_only**) | `kb.query relations for <entity_id>` | ✅ — rows carry `navigation_only: true` until evidence quotes are baked |
| Source pack for a claim | `kb.source_pack --name <n> --claim "<c>"` | ✅ |
| Single-claim grounding verdict (LLM) | `kb.audit_claim --name ... --claim ... --citation ...` | ✅ |
| Full audit of a char-wiki page (LLM) | `kb.audit_wiki --target arknights_lore_wiki/data/char_v3/<file>.txt` | ✅ |
| Full audit of a story-wiki page (LLM) | `kb.audit_wiki --target arknights_lore_wiki/data/stories/<event_id>.txt` | ✅ — kind auto-detected from path; story flow uses event-anchored source pack |

## Trust classes (read this before citing anything)

The KB carries data at three distinct trust levels. Mixing them is the most common source of bad audits.

1. **Ground truth.** Cite as evidence.
   - Raw stage text under `kb/data/events/<event_id>/stage_NN_*.txt`.
   - Raw char dossier sections under `kb/data/chars/<char_id>/{profile,voice,archive,skins,modules}.txt`.
   - Deterministic game-data fields (`character_table`, `storysets.json`, `card`).
   - Curated entities (`entities_curated.jsonl`) — human-vetted.
2. **Navigation leads.** Use to find evidence, never quote as evidence.
   - LLM-baked event / stage summaries (`kb/summaries/`).
   - `<关键人物>` edges in `char_to_events_summary`.
   - Typed relation rows (`kb/data/relations.jsonl`) — CLI marks each with `navigation_only: true`.
   - Cooccurrence pairs.
3. **Audit targets / circular leads.** Never use as evidence.
   - Published wiki pages under `arknights_lore_wiki/data/{stories,char_v3}/`.
   - Entities auto-seeded from those wiki pages (tier-C: `sources=["auto_from_wiki"]`).
   - Entities auto-seeded from summary `<关键人物>` extraction (tier-D: `sources=["kb/summaries:<关键人物>"]`).
   - The source pack envelope's `entity_navigation_only: true` flags these — heed it.

When `kb.lookup`'s output shows `entity_navigation_only: true`, the *identity* of the entity isn't audited — use it to point at raw chunks, then verify the claim against those chunks.

## What's in the KB

Two layers:

- **Raw layer** at `kb/data/` (gitignored, regenerable from `ArknightsGameData` in minutes via `scripts/kb/build.py`):
  - Per-stage cleaned story chunks under `events/<event_id>/stage_NN_*.txt` (median 5K zh chars, max 21K).
  - Per-character **sectional** files under `chars/<char_id>/{profile,voice,archive,skins,modules}.txt` plus `manifest.json` and `storysets.json`. Read only the section you need.
  - JSON indexes: `events_by_family.json` (mainline / activity / mini_activity / operator_record / other), `char_to_events_deterministic.json`, `char_to_events_participant.json`, `char_to_events_summary.json`, `event_to_chars.json`, `stage_table.json`, `char_table.json`, optionally `char_alias.json`.
- **Summary layer** at `kb/summaries/` (in git, optionally LLM-baked via `scripts/kb/summarize.py`):
  - `events/<id>.md` — per-event 600-zh-char summary + 关键人物 list + 场景标签.
  - `stages/<event_id>/<NN>.md` — per-`<章节>` summary (same 4-tag shape, ≤200 字 核心剧情), baked by `kb_summarize --stages`. The chapter-level retrieval layer: event → its stage one-liners → pick a chapter → pull raw `正文`. When populated, its `<关键人物>` also feed stage-granular `summary`-source char↔stage edges (see "Edge confidence" below). (Code shipped; the corpus-wide bake may not be run yet — check whether `kb/summaries/stages/` is populated.)
  - **No per-char summaries in v1** — char data is already sectional and small (median ~5 KB, max ~11 KB total). Read `chars/<id>/manifest.json` for navigation, then specific section files for content.

Read event summaries first when picking which event to dig into. They're tiny. Drop down to raw only when the summary is insufficient.

### Source families (the primary navigation axis)

The corpus is divided into four content families, derived deterministically from `storyTxt` prefix and `entryType`:

| Family            | What's in it                          | Approx count |
|-------------------|---------------------------------------|--------------|
| `mainline`        | Main-story chapters (`obt/main/...`)  | ~17 events   |
| `activity`        | Side-story activities                 | ~51 events   |
| `mini_activity`   | Story collections                     | ~20 events   |
| `operator_record` | Operator-record / memory content (`obt/memory/...`) | **372 events** |
| `other`           | Residual (`obt/guide`, `activities/a001`, …) | ~1 event     |

For char-related Q/A, **operator_record** is usually the highest-yield family — most chars have a deterministic record there.

### Edge confidence: three layers + a tier

Every char↔stage link in the KB carries a `source` (and, for `participant`, a `tier`):

- **`deterministic`** — from a handbook storyset's `storyTxt` resolving to a story-review event. 372 such links. Ground truth; always passes any `--min-tier`. Trust these.
- **`participant`** — derived per stage from the cleaned chunk text, with a **`tier`**:
  - `speaker` — the char had ≥1 line of dialogue in that stage (`名字:台词`, materialized by `clean_script`). This is what "appears in" should mean by default — highest precision.
  - `named` — an alias appears in narration: a multi-char canonical zh name, an ASCII canonical name with a real word boundary (`W` ⊄ `World` but `W` ⊂ `W走`), a single-zh-char canonical seen ≥2× (or also listed in the event summary), or aliases summing to ≥2 mentions.
  - `mentioned` — a lone passing reference and nothing stronger. Kept as a recall floor; **dropped by default** (`--min-tier named`). When you see one, say "name-dropped", not "appears in".
  - `participant` edges are *additional* to deterministic ones (the exact stage that has a deterministic edge is not re-emitted as a participant).
- **`summary`** — from the `<关键人物>` tag of a baked summary, each surface name resolved through the alias index; catches chars referred to only by a title/nickname a name-grep misses. Treated as `tier=named` for `--min-tier`. *Event-scoped* (`stage_idx` is `null`) where only an event summary is baked; where the per-`<章节>` summary is baked (`kb_summarize --stages` → `kb/summaries/stages/<event_id>/<NN>.md`), its `<关键人物>` add **stage-granular** `summary` edges (real `stage_idx`, picked up by `stage_chars`) and the event-scoped edge for that `(char, event)` is dropped. So whether a `summary` edge has a `stage_idx` depends on whether that event's `<章节>` summaries have been baked yet.

`event chars` / `stage_chars` / `char appearances` take `--source {deterministic,participant,summary,all}` (default `all`) and `--min-tier {speaker,named,mentioned}` (default `named`). When precision matters, pin `--source deterministic` or `--min-tier speaker`.

### What the resolver does and doesn't cover (operator-only)

`kb_query char resolve <name>` is **operator-only** — it searches `character_table` `name` + `appellation` (English codename) plus, when present, the curated `arknights_lore_wiki/data/char_alias.txt`. Three possible outputs:

- `Resolved` — single operator match.
- `Ambiguous` — multiple operators share that display name (9 known duplicates: `暮落`, `郁金香`, `Sharp`, `Stormeye`, `Pith`, `Touch`, plus three `预备干员-*`). Also surfaces when a curated-alias canonical itself is ambiguous: e.g. `沉渊` is listed in `char_alias.txt` under `暮落`, but `暮落` collides on two `char_id`s, so `沉渊` resolves as `Ambiguous([char_512_aprot, char_4025_aprot2])` rather than being silently attached to either. The CLI prints all candidates; you (the agent) pick.
- `Missing` — no match. **Common cases:** the name is an NPC (`特蕾西娅`, `霜星`, `鼠王`), a title (`皇帝的利刃`), a group (`整合运动`), an alternate-body identity (`劳伦缇娅`), or a civilian name (`玛嘉烈`). About 90% of the curated alias entries are not recoverable from raw game data, so without the alias file even some real operator aliases will return `Missing`.

**Single-character operator names work.** 23 operators have one-character zh display names (e.g. `陈`, `年`, `夕`, `黑`, `令`, `空`, `阿`). These resolve normally. In the `participant` edge layer a *lone* narration hit of a one-char name stays at `tier=mentioned` (so `年` ⊄ "appears in" just because the prose says `今年`); it's promoted to `named` only when the char also speaks, the name appears ≥2×, or the event summary lists it. So with the default `--min-tier named` a `年`-the-operator participant edge means a real mention, not noise — but if you ever drop to `--min-tier mentioned`, verify a single-char hit by reading the stage.

**Before falling back to grep, try `kb_query entity resolve <name>`.** That's the broader resolver — it covers operators *and* curated non-operator entities (`绩`, `颉`, `神农`, `罗德岛`, … via `<lore_wiki_path>/data/entities_curated.jsonl`) *and* auto-seeded `entity_type="unknown"` placeholders (any `<关键人物>` surface name that turned up in a baked summary and didn't resolve). `entity resolve 绩` → `ResolvedEntity(ent_<6hex>)` once curated; while uncurated it's still `Resolved` (just `entity_type=unknown` until a curator types it). `entity get <id>` reads the full row. Operator-only checks should stay on `char resolve`; the broader entity layer is what you want for "is this a real named thing the corpus knows about?"

**For `博士` (player avatar / mainline protagonist), the protagonist dossier lives at `kb/curated/chars/ent_76be2e/{profile,archive,voice_about}.md`** and is reachable via `kb_query entity get ent_76be2e --section profile|archive|voice_about|all`. `entity resolve 博士` (or `Doctor` / `Dr.`) lands on the same id. `entity appearances ent_76be2e` lists every event where 博士 turns up in a baked summary's `<关键人物>`. The dossier is the only protagonist-specific surface — `char_id` / `card` / `cooccur` / `relations` remain operator-only by design.

**For "who does X mostly co-star with?", use `kb_query relations cooccur for <char_id>`.** Deterministic, derived from the WS-0 char↔stage edges — `co_stage_count` is the high-signal metric (both chars share an explicit stage), `co_event_count` is the wider net. Defaults to `--min-tier named` so lone `mentioned` participant edges don't drown the table. `cooccur top` lists the corpus-wide leaders; `cooccur between <a> <b>` is a fast yes/no for whether two chars overlap at all.

**For typed assertions like "is Amiya a Rhodes Island member?", use `kb_query relations for <entity_id>` and `relations between <a> <b>`.** Populated by the LLM bake at `scripts/kb/relations.py` (one call per operator over `profile.txt` + `archive.txt` + `voice.txt`; output: `kb/relations/chars/<char_id>.jsonl`; collated by `kb_build` into `kb/data/relations.jsonl`). Vocabulary: `member_of`, `ally_of`, `rival_of`, `family_of`, `mentor_of`, `subordinate_of`, `creator_of`, `identifies_as`, `origin_from` — plus any novel types the bake committed (flagged in bake warnings). Empty until you run the bake (`.venv/bin/python -m scripts.kb.relations --estimate` shows the cost first). A row whose `tail` is `null` is an ambiguous-tail assertion preserved with `tail_name` + `ambiguous_candidates` — the curator narrows it later via `entities_curated.jsonl`.

**When the resolver returns `Missing`, fall back to `kb_query grep "<name>"`.** The grep search is **literal substring by default** (use `--regex` only if you actually want regex semantics) and finds any occurrence in stage text or char-section files, regardless of entity type. For NPCs and groups, literal grep is the v1 retrieval mechanism, and it handles names with parentheses / hyphens / smart quotes (`AUS (群体)`, `Ishar-mla`, `"桥夹"克里夫`) correctly without escaping.

Example resolver flow when uncertain:
```
$ kb_query char resolve 玛嘉烈
{"kind": "missing", "candidates": []}     # alias file absent OR name truly unknown

$ kb_query grep 玛嘉烈
[{"event_id": "...", "stage_idx": 3, "snippet": "..."}, ...]   # literal substring; always works as a recall floor
```

## CLI surface (no LLM, fast)

All commands run from the lib repo root with `.venv/bin/python`:

```
.venv/bin/python -m scripts.kb.query family list
.venv/bin/python -m scripts.kb.query event list [--family mainline|activity|mini_activity|operator_record|other]
.venv/bin/python -m scripts.kb.query event get <event_id>
.venv/bin/python -m scripts.kb.query event chars <event_id> [--source deterministic|participant|summary|all] [--min-tier speaker|named|mentioned]
.venv/bin/python -m scripts.kb.query event stage_chars <event_id> <stage_idx> [--source ...] [--min-tier ...]
.venv/bin/python -m scripts.kb.query event stages <event_id>          # per-chapter listing: idx / name / avgTag / length — pick one <章节> to read
.venv/bin/python -m scripts.kb.query event stage <event_id> <stage_idx> [--text]
.venv/bin/python -m scripts.kb.query char resolve <name_or_alias>     # OPERATOR-ONLY; returns resolved/ambiguous/missing
.venv/bin/python -m scripts.kb.query char get <char_id> [--section profile|voice|archive|skins|modules|all] [--text]
.venv/bin/python -m scripts.kb.query char card <char_id_or_name>      # deterministic fact card: 基础档案 fields / 客观履历 verbatim / skin+module names / storysets — each tagged with its source table
.venv/bin/python -m scripts.kb.query char safe_appearances <char_id_or_name> [--include-narration]   # PREFER for audit/Q&A: storyset + summary + speaker-tier participant; suppresses 1-CJK narration noise.
.venv/bin/python -m scripts.kb.query char appearances <char_id_or_name> [--source deterministic|participant|summary|all] [--min-tier speaker|named|mentioned] [--limit N] [--all] [--count] [--group event] [--allow-short]   # raw / expert mode; default --limit 50; --allow-short suppresses the 1-CJK warning
.venv/bin/python -m scripts.kb.query char storysets <char_id>
.venv/bin/python -m scripts.kb.query grep "<text>" [--regex] [--in events|chars|summaries|all] [--limit N] [--all] [--count] [--group event]   # literal substring by default; default --limit 50; `summaries` scope searches baked summaries
.venv/bin/python -m scripts.kb.query summary event <event_id>
.venv/bin/python -m scripts.kb.query summary search "<query>" [--limit N]    # ranked literal search across baked event+stage summaries; default --limit 10
.venv/bin/python -m scripts.kb.query entity resolve <name>            # BROADER than `char resolve`: covers operators + curated named NPCs + auto-seeded unknowns
.venv/bin/python -m scripts.kb.query entity list [--type operator|npc|organization|location|group|protagonist|unknown]
.venv/bin/python -m scripts.kb.query entity get <entity_id> [--section profile|archive|voice_about|all] [--text]    # `--section` reads `kb/curated/chars/<entity_id>/` (non-operator dossier); v1 has 博士 (ent_76be2e) only
.venv/bin/python -m scripts.kb.query entity appearances <entity_id> [--limit N] [--all] [--count] [--group event]   # summary-source appearance rows for a non-operator entity (curated NPC / protagonist / auto-seeded). Default --limit 50.
.venv/bin/python -m scripts.kb.query relations cooccur for <char_id> [--limit N]     # other chars this one most-often co-appears with (deterministic, from WS-0 edges)
.venv/bin/python -m scripts.kb.query relations cooccur top [--limit N]               # highest-co-occurrence pairs corpus-wide
.venv/bin/python -m scripts.kb.query relations cooccur between <a> <b>               # one pair's co-occurrence (co_stage_count, co_event_count, sample events) or non-zero exit
.venv/bin/python -m scripts.kb.query relations for <entity_id>                       # typed assertions touching one entity — empty until the relation bake runs
.venv/bin/python -m scripts.kb.query relations between <a> <b> [--directed]
.venv/bin/python -m scripts.kb.query relations list [--type <relation_type>]
# `summary char <id>` is intentionally absent in v1 — read the char dossier directly via `char get`.
```

Output is JSON unless `--text` is set. JSON is short — designed to fit in your context. Raw `--text` of a stage may be 5-20 KB; pull only when needed. Per-section char text is much smaller (typically <2 KB per section), so prefer `char get <id> --section archive --text` over a full dossier dump.

## Workflow: ad-hoc Q/A

### Example A — operator that resolves cleanly

User asks: *"陈在哪些活动里出现过？"* (`陈` is a real single-character operator name; resolves directly. But narration words like `陈述`/`陈列`/`陈旧` substring-match `陈` — so the raw `appearances` view is full of false positives. Use `safe_appearances` for one-CJK names.)

1. `kb_query char resolve 陈` → returns `Resolved(char_010_chen)`.
2. `kb_query char storysets char_010_chen` → deterministic operator-record link(s). Read these first; they're guaranteed about this char.
3. `kb_query char safe_appearances char_010_chen` → storyset edges + summary edges + speaker-tier participant edges. The 1-CJK narration-substring problem is filtered out by construction; rows whose only matched aliases were single-CJK carry `warnings=["single_cjk_alias"]` so you know to read the stage before quoting it.
4. **Only if `safe_appearances` is too narrow:** widen with `kb_query char appearances char_010_chen --count --group event` first (cheap summary), then drop `--count` to inspect specific events. The CLI warns to stderr when you call raw `appearances` on a single-CJK name; pass `--allow-short` to silence the warning when you actually want the recall floor.
5. For each event you care about, `kb_query summary event <event_id>` for a short answer.
6. If the user wants a specific scene, `kb_query event stage_chars <event_id> <stage_idx>` returns the chars whose edge points at that exact stage (tighter than `event chars`, which spans the whole event). Then `kb_query event stage <event_id> <idx> --text` to read it.

### Example B — name that doesn't resolve (the `Missing → grep` fallback)

User asks: *"特蕾西娅在哪些剧情里出现过？"* (`特蕾西娅` is an NPC, not in `character_table`.)

1. `kb.lookup 特蕾西娅` → resolves to a tier-C wiki-derived entity (`ent_90a323`). The CLI may also flag ambiguity: aliases like `殿下` and `预言家` are also attached to other entities. If ambiguous, pick the id and rerun. **The wiki-derived `<其他名称>` list isn't audited** — `entity_navigation_only: true`. Don't use the alias list itself as a fact; use it as a name hint.
2. `kb_query summary search "特蕾西娅" --limit 10` → ranked event hits across baked summaries, with hit counts + snippets. This is the middle rung between resolve and grep — far cheaper than dumping every match.
3. For deep recall: `kb_query grep "特蕾西娅" --group event --count` first (cheap count), then `--group event --limit 5` to inspect a few groups. The `--count`/`--limit`/`--group` knobs keep the output bounded.
4. Read the most-mentioned events via `event stage <id> <idx> --text`; pull `summary event <id>` for context.

The same flow handles names with parens / hyphens / smart quotes (`AUS (群体)`, `Ishar-mla`, `"桥夹"克里夫`) — `grep` is literal by default, so no escaping needed. Default `--limit 50` prevents floods; pass `--all` only if you really need every row.

**Don't dump the raw event into your context unless the question requires it.** Stage-level granularity is usually enough. **Don't pull every char section** — if the question is about voice lines, `--section voice` is enough; archives, `--section archive`; etc.

## Audit recipes

Three building blocks compose the audit layer. Each runs independently from the CLI; the `audit-wiki-page` skill chains them with three user gates. See `.claude/skills/audit-wiki-page/SKILL.md` for the gated workflow.

### Recipe 1 — Ground one wiki claim (`kb_source_pack` + `kb_audit_claim`)

The cheapest unit. Given a claim string + an optional citation, `kb_source_pack` (no LLM) returns a JSON evidence bundle: raw stage chunks, handbook sections, voice lines, the deterministic card, relation hints, and the `unresolved` list of citation slots that didn't bind. `kb_audit_claim` then runs one LLM call against the frozen pack and emits `有依据 / 无依据 / 不确定` + a verbatim quote — code-rechecked against the pack so the LLM can't drift to "facts" outside the bundle.

```
.venv/bin/python -m scripts.kb.source_pack \
    --claim "她仅凭书刀便令整座玉门瞬间断电" \
    --char-id char_010_chen \
    --citation "（出自：干员档案/赤刃明霄陈）" \
    > /tmp/pack.json
.venv/bin/python -m scripts.kb.audit_claim --pack-file /tmp/pack.json
```

The intermediate file is the *gate* between deterministic retrieval and the paid LLM call. Inspect the pack JSON when a verdict surprises you (`unresolved` non-empty? `stages[0].truncated`? `relation_hints` empty?). For a richer pack, tune `--max-stages` / `--max-stage-chars` upstream.

### Recipe 2 — Audit a full wiki page (`kb_audit_wiki`)

Wraps the deterministic passes + per-claim grounding into one run. Dispatches on target kind:

- `data/char_v3/<file>.txt` → **char audit** (six passes; source pack anchored on char_id/entity_id).
- `data/stories/<event_id>.txt` → **story audit** (four passes; source pack anchored on event_id, ranks the event's own stages by literal overlap).

Output: a markdown report at `tmp/audit/<basename>_<ts>.md`.

```
.venv/bin/python -m scripts.kb.audit_wiki \
    --target /path/to/char_v3/char_010_chen.txt \
    --max-claims 10                              # cap LLM spend
    # --dry-run                                  # skip LLM, see the budget
    # --no-llm                                   # deterministic passes only
    # --kind story                               # force kind if path is outside the wiki tree
```

**Char audit (six passes):**

1. `tags` — required `<char_wiki_tags>` present + non-empty.
2. `xref` — `<相关角色>` resolves; `<相关活动>` is a real event.
3. `entity_diff` — chars at speaker/named tier in this page's `<相关活动>` events but absent from `<相关角色>` + `<详细介绍>`.
4. `card_check` — surfaces the deterministic card next to `<简要介绍>` (informational; the per-claim grounding catches the actual basics contradictions).
5. `relation_navigation` — `<相关角色>` ↔ `relations.jsonl` drift, in both directions. **Navigation only** — the current bake has no `quote`/`evidence` field, so it never marks a claim *supported*.
6. `claim_grounding` (LLM) — one `audit_claim` call per parsed claim from `<剧情高光>` / `<战斗表现>` / `<trivia>` / `<详细介绍>`.

**Story audit (four passes):**

1. `tags` — required `<story_wiki_tags>` present + non-empty.
2. `event` — `<ID>` resolves to a real event in the KB.
3. `story_omission` — chars at speaker tier in the event's stages whose name never appears in `<关键人物>` + `<角色剧情概括>` + the page haystack. Signal 1 from `DESIGN.md:609-611`.
4. `claim_grounding` (LLM) — one `audit_claim` call per parsed `<剧情高光>` claim. Pack pulls candidate stages from the event itself (ranked by literal overlap against the claim).

Hash-gated: `tmp/audit/manifest.json` records each page's SHA-256 + run signature (including kind); re-running on an unchanged page is a no-op (`--force` to override).

### Recipe 3 — Cross-page consistency probe (`kb_consistency`)

`kb_audit_wiki` is single-page. The cross-page failure mode (shu vs nian on Sui rank; TC-1 黍/弟弟 over-identification) needs a separate seed:

```
.venv/bin/python -m scripts.kb.consistency --head char_2025_shu --markdown
```

Three deterministic seeds, all scoped to the `--head` (without scoping, a full-corpus walk emits 900+ findings):

- `shared_named_entity_drift` — names mentioned in `<相关角色>` on ≥2 pages; surfaces every bullet verbatim so an LLM follow-up can spot description drift. The `max_pages_per_name` cap (default 8) drops universal references (`博士` on 218 pages).
- `hinted_relation_over_id` — relation rows whose `tail` is null (curated hint OR bake-ambiguous candidates) — the head's char_v3 page that commits to a single name for that role is a candidate over-identification.
- `sibling_card_conflict` — `family_of` edges (sibling-shape via notes heuristic) whose cards disagree on `nationId` / `种族` / `出身地` / `生日`.

Each finding includes a `suggested_source_pack` query — feed it into Recipe 1 for an LLM verdict on the question. The cleanest pattern is two shell steps with intermediate files (`kb_audit_claim` expects `--pack-file`, not stdin):

```
.venv/bin/python -m scripts.kb.consistency --head char_2025_shu > /tmp/probe.json
CLAIM=$(jq -r '.shared_named_entity_drift[0].suggested_source_pack.claim' /tmp/probe.json)
.venv/bin/python -m scripts.kb.source_pack \
    --claim "$CLAIM" --char-id char_2025_shu > /tmp/pack.json
.venv/bin/python -m scripts.kb.audit_claim --pack-file /tmp/pack.json
```

### Recipe 4 — End-to-end: the `audit-wiki-page` skill

When a user asks "audit `<wiki path>`", invoke the skill — it walks the six steps with three gates so no LLM call slips through without confirmation. See `.claude/skills/audit-wiki-page/SKILL.md`. The skill is the production path; running the recipes by hand is for spot-checks or building intuition about a specific failure mode.

### Recipe 5 — Free-form name lookup (`kb.lookup`)

When you want to know what the KB has on a character but don't have an
id handy — or the user mentioned a non-operator by name — the read-path
CLI is the fastest way in. No LLM call; no `--char-id` needed.

```bash
.venv/bin/python -m scripts.kb.lookup 作家 --md         # tier-C NPC, markdown
.venv/bin/python -m scripts.kb.lookup 博士 --md         # protagonist, markdown
.venv/bin/python -m scripts.kb.lookup char_010_chen     # operator, JSON
.venv/bin/python -m scripts.kb.lookup extended_char_zuo_jia  # by wiki stem
```

The CLI runs the resolver, builds a source pack, and prints it. The
output carries entity metadata (id, type, aliases), every appearance,
any curated dossier sections, and overlap-ranked candidate stages
(without `--claim`, "overlap" is 0 and ranking falls back to
appearance order; with `--claim` the ranker scores by literal overlap).

Three exit codes worth knowing:
- `0` — resolved; pack on stdout.
- `2` — **ambiguous**; candidate ids on stderr, no stdout. Pick one and
  rerun with the explicit id.
- non-zero non-2 — **missing**; the name isn't in the entity registry.
  Either curate it (add to `entities_curated.jsonl`) or fall back to
  `kb_query grep_text`.

This pairs with `kb.audit_claim --name <name> --claim "..."` when you
want to spend on an LLM verdict against the assembled pack — same
resolver, same source pack, just adds the audit call on top.

### Recipe 6 — Per-claim agentic verifier: the `audit-claim` skill

When `kb_audit_wiki` returns 不确定 / 无依据 on a claim and you suspect the source pack didn't reach the right stage, invoke the per-claim agentic skill instead of re-running the fixed pipeline at higher cost. The skill prefers **free recall** primitives — citation fetch + verbatim grep — and only pays for an LLM call once the right pack is assembled.

See `.claude/skills/audit-claim/SKILL.md` for the workflow. Typical loop, in escalating cost order:

1. **Diagnose** the claim shape — has `（出自…）` citation? Quoted `<name>:<text>` dialogue lines? Distinctive CJK 4-grams (`我好想你`, `航行日志`, `欢迎回来，凯尔希`)?
2. **Free recall** — fetch the cited chunk via `kb.query event stage / char get / summary event`, *or* grep the distinctive phrases scoped to the event: `grep -rln "<phrase>" kb/data/events/<eid>/`. Intersection of phrase hits ≈ the source stage.
3. **Free fallback** (when grep misses) — pull stage summaries (`kb/summaries/stages/<eid>/*.md`, ~1KB each) + 1 Gemini Flash call to ask "which stages likely contain this claim?"
4. **Verdict** — assemble the stages into a frozen pack; `kb.audit_claim --pack-file <pack.json> --llm cli --model gemini-3.1-pro-preview` for the judgement.

**Why this exists:** the literal-overlap ranker in `_select_candidate_stages` (`libs/kb/source_pack.py`) scores stages by claim-text n-gram overlap. When a wiki claim's distinctive vocabulary concentrates on the *setup* (e.g. main_17 claim #4: 代码转移, 转储盒, 创生舱) but the *climax dialogue* lives in a later stage that overlaps mainly on high-frequency tokens (凯尔希/Mon3tr/我/欢迎回来), the climax stage drops out of the top-K and the verdict comes back 无依据 — a false positive. A grep on the climax-only phrase ("我好想你" in claim #4) finds the right stage instantly. **All free-path tools are listed in "Capabilities at a glance" above — the skill just composes them.**

## When to use which LLM backend

- **Default (Gemini CLI):** cheap, long context, good at zh. Use for bulk summarization and audit work.
- **Gemini API (gai):** when CLI is flaky or when you want concurrency. Costs the same.
- **Claude CLI:** for a "second opinion" on an audit, or when you want output in a slightly different register. Adds variance for cross-checking — useful when the Gemini result feels off.

To compare two backends on one task:
```
.venv/bin/python -m scripts.kb.audit_wiki --target /path/to/char_v3/char_xxx.txt --llm cli    --max-claims 5
.venv/bin/python -m scripts.kb.audit_wiki --target /path/to/char_v3/char_xxx.txt --llm claude --max-claims 5 --force
diff -u tmp/audit/char_xxx_*.md
```

## What NOT to do

- **Don't** read `arknights_lore_wiki/data/stories/<id>.txt` and treat it as primary source for Q/A. It's an LLM-generated summary that may have hallucinations. Use the raw KB for ground truth.
- **Don't** build the KB by writing your own parser. Reuse `scripts/kb/build.py` (and `libs/core/game_data.py` underneath).
- **Don't** call an LLM directly from your context for bulk summarization. Use `scripts/kb/summarize.py` or `scripts/kb/audit_wiki.py` so the call happens out-of-context.
- **Don't** commit `kb/data/`. It's gitignored; verify with `git status` if unsure.
- **Don't** hand-edit `kb/summaries/`. Re-run `scripts/kb/summarize.py` if a summary is wrong.

## When summaries are stale

`kb/summaries/manifest.json` records the source-text hash for each summary. `scripts/kb/summarize.py` rebuilds only stale entries. After a `git pull` of `ArknightsGameData`, re-run `scripts/kb/build.py` first; then `scripts/kb/summarize.py` will detect the deltas.

## Where to file bugs

This guide is part of the code. If a workflow recipe doesn't match reality, either the code or this doc is wrong — surface it with the user before patching either.

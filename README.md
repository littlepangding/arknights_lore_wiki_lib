# arknights_lore_wiki_lib

> 🌐 **English** · [简体中文](./README.zh-Hans.md)

Scripts that turn the upstream `ArknightsGameData` JSON dump into:
1. A published lore wiki (story summaries, character pages) at [`arknights_lore_wiki`](https://github.com/littlepangding/arknights_lore_wiki).
2. An agent-readable knowledge base on top of the raw game data (Q/A, audits).

LLM work is offloaded to the Gemini CLI / Gemini SDK / Claude CLI so the orchestrating agent doesn't burn its own context window.

## How the three repos fit together

```
ArknightsGameData/        (upstream, read-only — pulled from the game data project)
        │
        ▼  parsed by libs/core/game_data.py
this repo (arknights_lore_wiki_lib/)
        │
        ▼  written by scripts/compile_website.py + the LLM scripts
arknights_lore_wiki/      (the published wiki: data/*.txt + docs/*.md)
```

Paths to the other two are wired via `keys.json` (gitignored — see Setup).

## Setup

```bash
git clone git@github.com:littlepangding/arknights_lore_wiki_lib.git
cd arknights_lore_wiki_lib
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Create `keys.json` next to this README:

```json
{
  "lore_wiki_path": "/abs/path/to/arknights_lore_wiki",
  "game_data_path": "/abs/path/to/ArknightsGameData",
  "llm_backend": "cli",
  "llm_model": "gemini-3-flash-preview",
  "genai_api_key": "..."
}
```

Run everything from the repo root with the venv (`keys.json` is loaded by relative path):

```bash
.venv/bin/python -m scripts.<name>
```

## What you can do

### 1. Update the lore wiki when game data updates

After pulling new content into `ArknightsGameData/`, the end-to-end flow is:

> find new stories → confirm with user → LLM-summarize each → extract candidate chars → confirm → LLM-generate per-char wiki → compile site → commit & PR.

Don't piece it together by hand. Invoke the orchestrating skill from Claude Code:

```
/update-lore-wiki
```

The skill enforces the human review gates and validation passes that the user requires before any LLM call. See `.claude/skills/update-lore-wiki/SKILL.md`.

### 1b. Post-process and export the website (no LLM, one command)

```bash
.venv/bin/python -m scripts.update_website        # -> dist/website, uses keys.json; or --wiki-path / --game-data-path
```

It runs four steps, each also usable alone and safe to repeat:

| Step | Does |
|---|---|
| `scripts.postprocess_wiki` | Replaces leftover `{@nickname}` / `{@nbs}` in the wiki's `data/`, and writes `data/story_refs.json`: the story behind each （出自 …） note and 《story》 mention. `--check` only reports. |
| `scripts.compile_website` | `data/` → `docs/*.md`, now with those links. Without `story_refs.json` it renders as before. |
| `scripts.fetch_site_assets` | Portraits (operators and story characters), class icons, faction logos and event art into `tmp/site_assets`; downloads only what is new. |
| `scripts.export_website` | `docs/` → a static website: search, class filter, hover cards, light/dark, phone layout. |

- Story characters get the picture that is on screen while they speak in the stories their page lists. To correct one, edit `website/portraits.json`: `{"extended_char_x": "avg_npc_1_1#1$1"}` uses that picture, `null` uses none.
- `--verify` (optional, LLM cost; works with `--llm claude|cli|gai`) lets a vision model look for wrong portraits. Only new matches are asked about.
- Links are relative, so the folder can be served under any path. `--base-url` sets the canonical address (default https://arknightswiki.com/); `--clean-urls` drops `.html` from links, which Cloudflare Pages needs; `--index` lets search engines in and writes `sitemap.xml`.
- The pictures belong to Hypergryph and are never committed (`tmp/` is gitignored). `--no-assets` builds a text-only site.
- Credits on the site: `MAKERS` in `scripts/export_website.py`.

Agents: use the `update-website` skill.

### 2. Build the knowledge base (no LLM)

```bash
.venv/bin/python -m scripts.kb.build
```

Reads `ArknightsGameData/` (and, when present, the baked `kb/summaries/` for the event-scoped `summary` char↔event edge layer — no LLM call), writes deterministic per-stage and per-character chunks under `kb/data/` (gitignored), plus a handful of JSON indexes. Runs in ~10s against the live corpus. Idempotent; default-on prune.

### 3. Query the knowledge base

The KB is designed for command-line consumption by an agent or a human:

```bash
.venv/bin/python -m scripts.kb.query event list --family activity
.venv/bin/python -m scripts.kb.query event get act46side
.venv/bin/python -m scripts.kb.query event stages act46side          # per-chapter listing; pick a <章节> to read
.venv/bin/python -m scripts.kb.query event chars act46side                       # who's in this event — each row has a tier
.venv/bin/python -m scripts.kb.query event chars act46side --min-tier speaker    # only chars who actually had dialogue
.venv/bin/python -m scripts.kb.query event chars act46side --source deterministic # only the exact handbook-storyset links
.venv/bin/python -m scripts.kb.query char resolve 阿米娅
.venv/bin/python -m scripts.kb.query char get char_002_amiya --section voice
.venv/bin/python -m scripts.kb.query char appearances char_002_amiya             # every (event, stage) this char shows up in, tiered
.venv/bin/python -m scripts.kb.query char card char_002_amiya          # deterministic fact card (basics / 客观履历 / skins / modules / storysets)
.venv/bin/python -m scripts.kb.query grep 巨枭 --in summaries          # search the baked event summaries (high-signal); also --in events|chars|all
.venv/bin/python -m scripts.kb.query entity resolve 作家                # entity layer: operators + curated NPCs + auto-seeded unknowns
.venv/bin/python -m scripts.kb.query entity get ent_dab856              # one entity record (id, kind, names, sources)
.venv/bin/python -m scripts.kb.query relations for char_010_chen        # typed assertions touching one entity (after `kb.relations` bake)
.venv/bin/python -m scripts.kb.query relations between char_010_chen char_1050_chen3
.venv/bin/python -m scripts.kb.query relations cooccur char_010_chen    # deterministic char-pair co-occurrence (always available)
.venv/bin/python -m scripts.kb.lookup 作家                              # free-form name → assembled dossier (no LLM); --md for navigation summary
.venv/bin/python -m scripts.kb.lookup 作家 --claim "作家讲述塔拉的故事"   # rank candidate stages by overlap with the claim
```

JSON output by default; `--text` returns raw chunks where applicable. The fact card is deterministic (parsed from `character_table` + `handbook_info_table`, every field tagged with its source) — it's the cheapest correctness anchor for checking a wiki page's basics. `kb.lookup` is the read-path companion to `kb.audit_claim --name`: it takes any free-form name / alias / id, resolves through the entity registry (ambiguous names exit 2 with all candidates listed), and dumps the same source pack the auditor would feed the LLM.

**Char↔stage edges come in three layers** (`event chars` / `char appearances` merge them; `--source` picks one):
- `deterministic` — the exact handbook-storyset links (372/372 verified). Ground truth; always passes any `--min-tier`.
- `participant` — derived from the cleaned chunk text, with a `tier`: `speaker` (had ≥1 line of dialogue — the default meaning of "appears in"), `named` (named in narration; ASCII names use a real word boundary so `W` ⊄ `World`, single-zh-char names need ≥2 hits or a summary hit), `mentioned` (a lone passing reference — kept as a recall floor, dropped by default).
- `summary` — *event-scoped* (`stage_idx` is `null`): the `<关键人物>` of a baked event summary, resolved through the alias index. Catches chars referred to only by title/nickname a name-grep misses.

`--min-tier {speaker,named,mentioned}` (default `named`) thresholds the `participant` edges; `deterministic` edges always survive it.

### 4. Bake LLM summaries (`kb/summaries/`)

Optional layer — small zh summaries committed to git as a navigation aid. Two flavours: per-event (default) and per-`<章节>` (`--stages`, output under `kb/summaries/stages/<event_id>/<NN>.md` — the chapter-level retrieval layer; ~1937 stages, always single-pass).

```bash
.venv/bin/python -m scripts.kb.summarize --event story_12fce_set_1   # one event
.venv/bin/python -m scripts.kb.summarize                              # all events (token cost)
.venv/bin/python -m scripts.kb.summarize --stages                     # all stages (token cost — biggest bake)
.venv/bin/python -m scripts.kb.summarize --stages --event act46side   # just one event's chapters
.venv/bin/python -m scripts.kb.summarize --llm cli --model gemini-3.1-pro-preview
.venv/bin/python -m scripts.kb.summarize --stages --estimate          # dry-run: how many stages / LLM calls / ~tokens are left
```

Source-hash cache: re-runs over unchanged events are no-ops (no token re-spend). A real run streams a per-event progress line (`[i/N] <event_id>  done X/Y ev  ~tok_done/tok_total  elapsed  ETA ~…`) so a multi-hour bake isn't silent. Malformed-tag responses are first repaired heuristically (unclosed trailing tag, full-width brackets, markdown labels) before any re-ask; the raw text of *every* model response is archived under `llm_archive/<date>/` (gitignored — they cost tokens and the committed `.md` keeps only a canonicalized subset; `--no-archive` to skip, `--archive-dir` / `keys.json llm_archive_path` to relocate). `--estimate` calls no LLM — it just prints the projected cost (events to run, single vs multi pass, LLM calls, input/output/total chars ≈ tokens) of the run that *would* happen; honors `--event` / `--force`.

A read-only QA report over the baked summaries lives at `scripts.kb.summary_qa` (markdown by default, `--json` to switch): flags `<关键人物>` rows whose name failed to resolve, summaries that under-mention top participants, etc. — useful before promoting a summaries bake into a relations or audit run.

### 5. Bake typed relations (`kb/relations/`)

One LLM call per operator reads `profile.txt` + `archive.txt` + `voice.txt` and emits typed assertions (`member_of`, `mentor_of`, `identifies_as`, …) with grounded evidence — each row is `type;tail;source_section;quote;notes`, where `quote` is one line copied verbatim from the handbook. Per-char files land at `kb/relations/chars/<char_id>.jsonl` (committed). The collated view at `kb/data/relations.jsonl` (and the `kb.query relations for|between|cooccur` answers) is rebuilt by `kb.build` from these per-char files plus the curated override.

```bash
.venv/bin/python -m scripts.kb.relations --char char_002_amiya          # one operator
.venv/bin/python -m scripts.kb.relations                                 # all operators (token cost)
.venv/bin/python -m scripts.kb.relations --estimate                      # dry-run: chars left, calls, ≈ tokens
.venv/bin/python -m scripts.kb.relations --llm cli --model gemini-3.1-pro-preview
```

Hash-gated manifest at `kb/relations/manifest.json`: unchanged handbooks are skipped on re-run (no token re-spend; `--force` overrides). Persisted after every write — a kill / quota wall mid-bake never loses paid-for work; just re-run to resume. Generic IS-mode reserve-operator placeholders (`char_504`–`char_507`, `char_600`–`char_617`) are excluded by default — their handbooks are empty, so the LLM hallucinates citations against general game knowledge. Post-bake, re-run `kb.build` so the new per-char files collate into `kb/data/relations.jsonl` and become visible to `kb.query relations …`.

### 6. Audit a published wiki page against the KB

Once a `char_v3/<file>.txt` or `data/stories/<event_id>.txt` page exists, you can check it against the KB for omissions, wrong attributions, and ungrounded claims. Target kind is auto-detected from the path (`--kind char|story` to override):

- **Char wikis** — six passes: `tags` / `xref` / `entity_diff` / `card_check` / `relation_navigation` (all code, free) + `claim_grounding` (LLM — one call per parsed `<剧情高光>` / `<战斗表现>` / `<trivia>` / `<详细介绍>` claim).
- **Story wikis** — four passes: `tags` / `event` / `story_omission` (all code, free; `story_omission` flags speakers in stages absent from `<关键人物>` + `<角色剧情概括>` + the page haystack — Signal 1) + `claim_grounding` (LLM, source-pack anchored on the event).

Plus a cross-page consistency probe. End-to-end gating means each LLM call is confirmed before it runs:

```bash
.venv/bin/python -m scripts.kb.health                                       # is the KB built? counts + staleness
.venv/bin/python -m scripts.kb.audit_wiki --target arknights_lore_wiki/data/char_v3/char_010_chen.txt --dry-run
                                                                            # deterministic passes + claim/budget estimate (no LLM)
.venv/bin/python -m scripts.kb.audit_wiki --target arknights_lore_wiki/data/stories/act12side.txt --dry-run
                                                                            # story audit auto-detected from the path
.venv/bin/python -m scripts.kb.audit_wiki --target ... --llm cli --model gemini-3-flash-preview
                                                                            # full run incl. per-claim grounding
.venv/bin/python -m scripts.kb.audit_wiki --target ... --no-llm             # deterministic only — skip LLM grounding entirely
.venv/bin/python -m scripts.kb.source_pack --char char_010_chen --claim "<one claim>" --citation "干员档案"  # what the auditor would feed the LLM
.venv/bin/python -m scripts.kb.audit_claim --pack <pack.json> --claim "..." --llm cli                       # grade a single claim
.venv/bin/python -m scripts.kb.consistency --head char_010_chen                                              # cross-page deterministic probe
```

`audit_wiki` is hash-gated via `tmp/audit/manifest.json`: re-running the same target without `--force` is a no-op. Output is a markdown report at `tmp/audit/<basename>_<timestamp>.md` (gitignored) with one section per pass. `--max-claims N` caps LLM spend per run (default 50). `consistency` runs three deterministic seeds — `shared_named_entity_drift`, `hinted_relation_over_id`, `sibling_card_conflict` — surfacing the cross-page contradictions a single-page audit can't see. **The whole flow is report-only — nothing in `arknights_lore_wiki/` is written.** For interactive use, invoke `/audit-wiki-page` (below) instead of running these by hand.

## Skills (Claude Code)

Repo-local skills under `.claude/skills/` orchestrate the multi-step flows so you don't have to piece them together by hand. Invoke from a Claude Code session by mentioning the skill name (or just describing the task — the trigger phrases in each `SKILL.md` will match):

| Skill | What it does |
|---|---|
| `update-lore-wiki` | The end-to-end wiki update flow after game data lands: find new stories → confirm → LLM-summarize → discover candidate chars → confirm → LLM-generate char wikis → compile → PR. Enforces the human review gates before any LLM call. |
| `refresh-kb` | Bring `kb/data/` (deterministic build), `kb/summaries/` (LLM event + stage summaries), and `kb/relations/` (LLM typed relations) up to date. Same flow handles first-time full builds and later incremental refreshes; `kb.build` is idempotent and the LLM bakes are hash-skip cached, so re-running over unchanged content costs nothing. |
| `audit-wiki-page` | Audit one wiki page (`char_v3/<file>.txt` or `data/stories/<event_id>.txt` — kind auto-detected) against the KB: 5 deterministic passes (char) / 3 (story) + per-claim LLM grounding + cross-page consistency probe. Three human gates around the LLM calls. Report-only — never writes to `arknights_lore_wiki/`. |
| `audit-claim` | Agent-orchestrated verifier for ONE claim. Cheap-first: tries citation fetch + rare-phrase grep (free, 0 LLM) before paying. Only escalates to a Gemini Flash semantic-pick on stage summaries when grep misses, then a Gemini Pro verdict against a frozen pack. Use as the surgical fallback when `audit-wiki-page` returns 不确定 / 无依据 and you want to verify whether the literal-overlap ranker reached the right stage. |

Each skill lives in its own folder under `.claude/skills/`. Read the `SKILL.md` to see the exact preconditions, workflow, and trigger phrases.

## Layout

```
libs/
  core/           # shared utilities (used by both wiki-gen and KB)
    bases.py        # tag schema, extract_tagged_contents, validation, get_value
    game_data.py    # parse ArknightsGameData JSON; clean_script
    llm_clients.py  # unified Gemini CLI / SDK / Claude CLI dispatch
  ui.py           # render data/*.txt → docs/*.md for the published wiki
  kb/             # the knowledge-base package (paths, chunker, indexer, query, cards, entities,
                  #  participants, cooccurrence, relations, relations_bake, summarize,
                  #  summary_qa, citations, health, source_pack, audit_claim, audit_wiki,
                  #  consistency)
scripts/
  find_new_stories.py + find_chars_in_new_stories.py  # update-flow helpers
  get_story_wiki.py + get_char_wiki_v3.py             # LLM generators
  compile_website.py                                   # render wiki docs
  kb/             # KB CLIs — build / query / lookup / summarize / summary_qa / relations
                  #  / health / source_pack / audit_claim / audit_wiki / consistency
kb/                # KB on-disk artifacts (single top-level anchor)
  data/             # deterministic raw chunks + indexes  (gitignored)
  curated/          # hand-edited overrides              (committed)
  relations/        # LLM-baked per-char typed relations (committed)
  summaries/        # LLM-baked event + stage summaries  (committed)
tests/             # pytest, mock-only — no real LLM calls in CI
docs/              # design history (REQUIREMENTS, DESIGN, PROMPTS, DECISIONS, reviews/)
```

## Going deeper

- **Implementation/reviewer:** read `docs/DESIGN.md` (architecture + risks) and `docs/DECISIONS.md` (substantial-decision log).
- **Agent using the KB for Q/A or audits:** read `docs/AGENTS_GUIDE.md`.
- **Modifying a prompt:** read `docs/PROMPTS.md`.
- **Visual schema:** [`docs/schema/`](./docs/schema/) — interactive concept map + char-name lookup-flow diagram, served via GitHub Pages from `/docs`. Live at `https://littlepangding.github.io/arknights_lore_wiki_lib/schema/` once Pages is enabled.
- **AI assistant orientation:** the per-folder `CLAUDE.md` files are a terser-and-current operational briefing.

## Conventions

- All commands run from the repo root.
- Always use `.venv/bin/python` — system Python on macOS hits PEP 668.
- `keys.json` is gitignored and contains an API key. Never commit it.
- Each generated file write uses an atomic temp + `os.replace` so a partial write never lands at the destination — load-bearing if you refactor.

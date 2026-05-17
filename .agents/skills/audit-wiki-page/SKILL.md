---
name: audit-wiki-page
description: Audit one Arknights char_v3 wiki page (`arknights_lore_wiki/data/char_v3/<file>.txt`) against the KB. Runs five deterministic passes (tags / xref / entity_diff / card_check / relation_navigation) + per-claim LLM grounding + cross-page consistency probe. TRIGGER when the user says "audit `<wiki path>`", "audit the wiki page for `<char>`", "check claims on `<char>`'s page", "verify `<char>` wiki against KB", "lore-accuracy audit", or references `kb_audit_wiki` / `kb_consistency`. Gate-heavy: every LLM call is confirmed by the user.
---

# Audit one wiki page against the KB

This skill orchestrates a single page audit using the Plan-A/B/C workbench: `kb_audit_wiki` (6-pass char_v3 audit), `kb_source_pack` + `kb_audit_claim` (per-claim grounding), and `kb_consistency` (cross-page probe). The output is **one markdown report** in `tmp/audit/` — the wiki is never written from this flow.

All paths/commands assume cwd is `arknights_lore_wiki_lib/`.

## Hard rules

- **Never call the LLM without a confirmation gate.** There are three gates (after deterministic passes, after source_pack review, after consistency probe). Show the user the estimate first; the LLM bill is real and per-claim spend adds up across an audit batch.
- **Report-only.** This flow never writes to `arknights_lore_wiki/`. Reports land in `tmp/audit/` (gitignored). If the user wants to rewrite the wiki page based on findings, hand off to `update-lore-wiki` — don't do it from here.
- **Surface malformed LLM output.** `audit_claim` parses `<判断>` / `<证据>` / `<说明>` with one retry built-in; persistent failures surface as `parse_warnings` on the verdict — show them.
- **One report per audit run**, named `<wiki_basename>_<timestamp>.md` so re-runs don't clobber. The manifest at `tmp/audit/manifest.json` hash-gates re-runs (the page's SHA-256 must change to re-bill).
- **`kb_audit_wiki` requires baked KB**: `kb/data/` (deterministic) + `kb/summaries/events/<id>.md` for any event the page cites + `kb/relations/chars/<id>.jsonl` for the head char. If any are missing, run `refresh-kb` first — don't try to audit on a half-built KB.

## Preconditions

1. **Working directory.** `arknights_lore_wiki_lib/` (the lib repo root). Verify `[ -f scripts/kb/audit_wiki.py ]`. `keys.json` is read via a relative path; running from elsewhere will fail.
2. **`.venv/`** present. If not: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
3. **Target page exists.** `arknights_lore_wiki/data/char_v3/<file>.txt`. If missing, the user is probably asking about an event/story page instead — `kb_audit_wiki` only handles char_v3 today (story audits are a future scope).
4. **KB is built.** `kb/data/` (raw) + `kb/summaries/` (event summaries) + `kb/relations/chars/` (typed bake) exist. If any is empty, route the user to `refresh-kb` first.

## Workflow (5 steps, 3 gates)

### Step 1 — Identify target + sanity check

The user says "audit `<path>`" or names a char. Resolve to a concrete `char_v3/<file>.txt` path:

```bash
TARGET="<lore_wiki_path>/data/char_v3/<file>.txt"   # absolute path
ls -la "$TARGET"                                      # must exist
```

If the user named a char by display name (e.g. "audit chen"), the page filename is the `char_id` for playable operators (`char_010_chen.txt`). For non-playable chars, `get_simple_filename(name)` gives the filename — read `libs/core/bases.py:get_simple_filename` if you need to resolve.

Quick health check before paying for any LLM call:

```bash
.venv/bin/python -m scripts.kb.health --no-staleness | python3 -c "
import json, sys
h = json.load(sys.stdin)
c = h['counts']
miss = len(h['staleness']['events_missing_summary'])
print(f'kb events={c[\"events\"]} chars={c[\"chars\"]}')
print(f'summaries events={c[\"event_summaries\"]}/{c[\"events\"]} (missing {miss})')
print(f'relations rows={c[\"relations\"]}')
"
```

If `event_summaries < events` or `relations == 0`, the audit will run but with degraded signal. Ask the user whether to run `refresh-kb` first.

If the target char has alters (`char_010_chen` ↔ `char_1013_chen2` ↔ `char_1050_chen3`), surface them — claims often cite alter archives:

```bash
CHAR_ID="$(grep -oE '<ID>[^<]+' "$TARGET" | sed 's/<ID>//')"
.venv/bin/python -m scripts.kb.query char alters "$CHAR_ID"
```

### Step 2 — Deterministic audit (no LLM)

Run `kb_audit_wiki` in `--dry-run` mode. This walks the five code passes + parses the claim list, but skips every LLM call. Output is a report at `tmp/audit/<basename>_<ts>.md` describing what *would* be audited.

```bash
.venv/bin/python -m scripts.kb.audit_wiki --target "$TARGET" --dry-run
```

Read the report. The five passes surface:

- `tags` — missing or empty required tags.
- `xref` — `<相关角色>` names that don't resolve to an operator/entity; `<相关活动>` event names that don't resolve.
- `entity_diff` — chars who are `speaker`/`named` tier in this page's `<相关活动>` events but aren't mentioned on the page (and the reverse).
- `card_check` — informational dump of the deterministic card alongside `<简要介绍>` so a reviewer can eyeball basics contradictions.
- `relation_navigation` — `<相关角色>` entries not in `relations.jsonl` + bake-asserted edges not on the page. **Informational only** (the current bake has no quote field, so this can't mark a claim *supported*).

Surface the punch list to the user. Compute the LLM budget:

```bash
.venv/bin/python -c "
from libs.kb import audit_wiki, paths, query, source_pack
from pathlib import Path
t = Path('$TARGET')
text = t.read_text(encoding='utf-8')
wiki = audit_wiki.parse_wiki(t, text)
claims = audit_wiki.all_claims(wiki)
print(f'claims parsed: {len(claims)} ({sum(1 for c in claims if c.citation)} have citations)')
print(f'sections: {sorted({c.section for c in claims})}')"
```

### GATE 1 — Confirm LLM spend

Tell the user: *"I'll audit N claims via `claim_grounding`. Each is one LLM call (gemini-3.1-flash by default). Estimated cost ≈ N × 2k tokens. Approve?"*

If they want to reduce scope, add `--max-claims K` to the next step's call. If they want to skip the LLM entirely (e.g. they just want the deterministic punch list), use `--no-llm` and skip to Step 4.

### Step 3 — Per-claim LLM grounding

Run the full audit (LLM hits):

```bash
.venv/bin/python -m scripts.kb.audit_wiki --target "$TARGET" \
    --max-claims "${K:-10}"                    # optional cap
    # --llm gai --model gemini-2.5-flash       # backend override
```

The orchestrator builds a `source_pack` for every claim (deterministic — raw stages, handbook, voice, card, relation hints), then runs `audit_claim` on each: the LLM emits `<判断>` (有依据 / 无依据 / 不确定), `<证据>` (a verbatim quote), and `<说明>`. The quote is **code-rechecked against the pack** — verdicts whose quotes don't appear in the pack get a `quote_not_in_pack` warning.

When the run finishes, the report at `tmp/audit/<basename>_<ts>.md` carries both the deterministic findings (Step 2) and a per-claim verdict table.

### GATE 2 — Review verdicts

Walk the verdict table with the user. Flag:

- Every `无依据` claim — the LLM thinks the wiki invented this. Show the source_pack lines so the user can decide if it's a real hallucination or a paraphrase the LLM misjudged.
- Every `不确定` claim — the LLM couldn't ground or refute. Often signal that the citation points at a non-canonical chunk (the chen3 archive's POV-flattening case).
- Every verdict with `quote_not_in_pack` in `parse_warnings` — the LLM cited something off-pack. Treat as `不确定` until verified.
- Every `有依据` whose `grounding_cite.text` doesn't actually appear in the claim's prose — sometimes the LLM grounds the wrong half of the sentence.

For any flagged claim where you want a second look, the agent can re-run with a richer pack:

```bash
.venv/bin/python -m scripts.kb.source_pack \
    --claim "<the claim>" \
    --char-id "$CHAR_ID" \
    --citation "<raw 出自 string>" \
    --max-stages 5 --max-stage-chars 12000 \
    > tmp/audit/pack.json
.venv/bin/python -m scripts.kb.audit_claim --pack-file tmp/audit/pack.json
```

### Step 4 — Cross-page consistency probe

`kb_audit_wiki` is single-page. The TC-1 (黍/弟弟) and shu-vs-nian regression vectors are cross-page — `kb_consistency` is the seed generator:

```bash
STEM="$(basename "$TARGET" .txt)"      # e.g. char_2025_shu
.venv/bin/python -m scripts.kb.consistency \
    --head "$STEM" --markdown \
    > tmp/audit/${STEM}_consistency_$(date +%Y%m%d-%H%M%S).md
```

The probe runs three seeds, **scoped to the head**:

- `shared_named_entity_drift` — names this page mentions in `<相关角色>` that other pages also describe; surfaces every bullet so the agent can spot contradictions.
- `hinted_relation_over_id` — bake rows with `tail=null` (ambiguous candidates OR curated hints) whose head is this char; surfaces page bullets that might over-identify the hint.
- `sibling_card_conflict` — family_of edges involving this char whose card fields (nationId / 种族 / 出身地 / 生日) disagree.

The probe is deterministic (no LLM cost). Each finding includes a `suggested_source_pack` query the agent can use for the optional LLM follow-up.

### GATE 3 — Review consistency findings + optional LLM follow-up

Walk the consistency findings with the user. Tell them: *"M cross-page questions surfaced. Each can be answered by one `source_pack` + `audit_claim` call (~2k tokens). Which (if any) to follow up?"*

For each approved question, run:

```bash
.venv/bin/python -m scripts.kb.source_pack \
    --claim "<from suggested_source_pack.claim>" \
    --char-id "<from suggested_source_pack.char_id, if set>" \
    > tmp/audit/probe_pack_${N}.json
.venv/bin/python -m scripts.kb.audit_claim --pack-file tmp/audit/probe_pack_${N}.json
```

The verdict goes into the consolidated report (Step 5). Probes the user dismisses are dropped — record the dismissal reason in the report so a future audit doesn't re-ask the same question.

### Step 5 — Synthesize the final report

The two report files (`<basename>_<ts>.md` from Step 3 and `<basename>_consistency_<ts>.md` from Step 4) are the deliverable. If the user wants one consolidated view, concatenate them; otherwise hand back both paths.

Summarize for the user in 3–5 lines:

- `N` deterministic findings (`e`/`w`/`i` breakdown).
- `M`/`K` claims audited (`有依据 / 无依据 / 不确定` count).
- `P` consistency probes surfaced; `Q` followed up.
- Top 3 actionable items the user should resolve (e.g. *"`绩` listed as 排行第三 here but `<other page>` says 排行第二 — verify"*).

Ask if they want to:
1. Open another audit (another page) — restart at Step 1.
2. Rewrite the wiki page based on findings — hand off to `update-lore-wiki` (`--force` regenerates from corrected sources).
3. Stop.

## Recovery / partial state

- **Crash during Step 3 (LLM batch):** the orchestrator processes claims sequentially and writes the report at the end, so a mid-batch crash loses that run. Re-run with `--force` — the manifest will reuse the deterministic findings from the dry-run cache if the page hash matches.
- **Wrong page hashed in manifest:** delete `tmp/audit/manifest.json`'s entry for the page, or pass `--force`.
- **Stale KB:** re-run `refresh-kb` to bake any missing summaries / relations. The audit will silently use stale data otherwise; only the hash-staleness flag in `kb_health` exposes the drift.

## Backend / model

Defaults come from `keys.json` (`llm_backend`, `llm_model`). Override per-step:

```bash
.venv/bin/python -m scripts.kb.audit_wiki --target "$TARGET" \
    --llm gai --model gemini-2.5-flash
```

For interactive single-claim work, `--llm claude --model claude-haiku-4-5` keeps the verdict latency low (≈3s/call) — useful when the user is reviewing each verdict at GATE 2.

## What this skill does NOT do

- Story-page audits (`data/stories/*.txt`) — `kb_audit_wiki` is char_v3 only; a story-audit equivalent is a future scope.
- POV-flattening detection — surface in the per-claim grounding if you spot it (multiple `据X描述` / `XX的说法` markers in the cited chunk), but no detector exists.
- Rewriting the wiki — `update-lore-wiki` owns generation; this skill is read-only.
- Bulk audit across many pages — the gate model is per-page. For a corpus sweep, the agent should drive `kb_audit_wiki` in a script without this skill's gates.

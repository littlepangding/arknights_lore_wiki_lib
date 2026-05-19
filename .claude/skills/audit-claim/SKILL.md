---
name: audit-claim
description: Agent-orchestrated verifier for ONE wiki claim against the KB. Cheap-first: try `（出自…）` citation fetch and rare-phrase grep (free, zero LLM) before paying for a verdict. Only escalate to a Gemini Flash summary-picker if free recall misses, then a Gemini Pro verdict against a frozen pack. TRIGGER when the user says "verify this claim", "ground claim `<text>`", "is this true: `<text>`", "audit one claim", or references `kb_audit_claim` for a single line. All LLM cost is on Gemini (not Claude). Report-only.
---

# Audit one wiki claim against the KB

Per-claim agentic verifier. The fixed `kb_audit_wiki` claim-grounding pipeline ranks stages by literal n-gram overlap and can miss the very stage that contains the climax (claim #4 / main_17 凯尔希的归来 — wiki quote `Mon3tr:我好想你......` ground-truth in stage 20, but stage 20 ranked outside top-6 because the overlap concentrated on the claim's setup vocabulary, not its dialogue). This skill prefers **cheap recall** primitives: citation fetch, rare-phrase grep, summary semantic-pick — and only invokes the LLM verdict once the right pack is assembled.

All paths assume cwd is `arknights_lore_wiki_lib/`. All commands prefixed with `.venv/bin/python` use the project venv.

## Hard rules

- **Free path first.** Always try `（出自…）` citation fetch + grep before any LLM call. If a phrase from the wiki claim is ≥4 CJK chars and lexically distinctive (e.g. `我好想你`, `欢迎回来，凯尔希`, `航行日志`), it almost always exists verbatim in exactly one stage. A 0-LLM grep wins over any ranked retrieval.
- **Never hand the agent the verdict.** The final 有依据 / 无依据 / 不确定 call is always `kb.audit_claim` against a *frozen* JSON pack — never Claude reasoning from its own context window. The pack is the gate; if the evidence isn't in the pack, the verdict can't see it.
- **Gemini for paid calls, not Claude.** The summary-picker step (Step 4) and the verdict step (Step 5) both shell out to Gemini via `--llm cli --model …`. Flash for the picker (screening); Pro for the verdict (judgement). Claude tokens stay on orchestration only.
- **Report-only.** Never write to `arknights_lore_wiki/`. Verdicts append to `tmp/audit/claims_<ts>.jsonl` or a per-claim report; the wiki page itself is untouched.
- **Surface the method.** Every verdict carries `method_used ∈ {citation, grep, summary_picker, source_pack_fallback}` so a reader can tell whether the verdict reached a hand-picked stage or fell through every layer.

## Preconditions

1. `cwd = arknights_lore_wiki_lib/` and `.venv/` present.
2. KB built: `kb/data/events/<event_id>/stage_*.txt` exist for the cited event(s); `kb/summaries/events/<id>.md` and `kb/summaries/stages/<id>/<NN>.md` for the picker fallback. `kb.health` → quick sanity check.
3. **Inputs to the skill:**
   - `claim` — the wiki claim text, verbatim
   - `context_id` — the page's anchor: `event_id` for stories, `char_id` (or `entity_id`) for char wikis
   - `citation` (optional) — the raw `（出自...）` string if present on the claim
4. Read `docs/AGENTS_GUIDE.md` if you haven't — it's the function-level manual for every KB tool you'll call.

## Workflow (5 steps, escalating cost)

### Step 1 — Diagnose claim shape (no LLM, no I/O)

Look at the claim text once. Classify what kind of recall the claim wants:

| Signal in the claim | What it means | What to try first |
|---|---|---|
| Citation `（出自…）` | Wiki author named a source | Step 2 (citation fetch) |
| Quoted dialogue `<name>:<text>` | Verbatim claim | Step 3 (grep the dialogue line) |
| Rare proper noun (`斯乔帕`, `创生舱`, `航行日志`) | Lexically distinctive | Step 3 (grep the phrase) |
| Generic narrative ("阿米娅压制石棺能量") | High-level paraphrase | Step 4 (summary picker) |

A single claim can carry multiple signals — record all of them; the agent works through them in order until evidence is sufficient or the claim is exhausted.

Extract candidates:
- **Citation slots:** parse via `libs/kb/citations.py:parse()` (or inline `kb.query citation resolve "<str>"` if available).
- **Dialogue lines:** `re.findall(r"^[一-鿿\w]+:.+$", claim, re.M)` — each match is a high-recall grep candidate. Strip the speaker prefix to get the actual line.
- **Rare phrases:** CJK runs ≥4 chars that aren't on a generic-word blocklist (`罗德岛`, `感染者`, `博士`, etc.). Sort by uniqueness in your knowledge of the corpus.

### Step 2 — Citation fetch (free, deterministic)

If a citation parsed cleanly, fetch the named chunk directly:

```bash
# event_stage citation, e.g. (出自《相变临界》·《面向旷野呼号》)
.venv/bin/python -m scripts.kb.query event stage <event_id> <stage_idx> --text > /tmp/cite.txt

# event_summary citation
.venv/bin/python -m scripts.kb.query summary event <event_id> --text > /tmp/cite.txt

# char_section citation, e.g. (出自《干员档案/赤刃明霄陈》)
.venv/bin/python -m scripts.kb.query char get <char_id> --section <name> --text > /tmp/cite.txt
```

If the cited chunk contains a verbatim or near-verbatim match for the claim, you can skip directly to Step 5 with a single-chunk pack. The wiki author told you where to look; honour it before second-guessing the citation.

### Step 3 — Grep (free, deterministic)

For each rare phrase / dialogue line from Step 1, run a literal grep scoped to the relevant event (or the whole corpus if `context_id` is a char):

```bash
# Event-scoped (faster, higher precision)
grep -rln "<phrase>" kb/data/events/<event_id>/

# Corpus-scoped (when context_id is a char wiki)
.venv/bin/python -m scripts.kb.query grep "<phrase>" --in events --group event --limit 10
```

**Intersection wins.** If two distinct phrases both hit the same `stage_*.txt`, that stage is almost certainly the source — fetch it. If multiple stages hit different phrases, pick stages by intersection-count descending; ties broken by total-hit count.

Verbatim dialogue (`<name>:<text>`) is the strongest grep target. Strip the speaker name (it may appear as a different speaker tag in source, e.g. `博士（多个选择）:` vs the wiki's `博士:`), grep the line body alone.

If grep returns ≥1 stage with strong signal, fetch the stage(s) and skip to Step 5. **Most claims resolve here.**

### Step 4 — Summary picker (1 Gemini Flash call, fallback)

Only when Steps 2-3 returned nothing. The claim is too paraphrased for literal grep.

Read all stage summaries for the cited event(s):

```bash
ls kb/summaries/stages/<event_id>/
# each NN.md is ~1KB; the whole event's summaries fit in ~30KB for a 24-stage event
```

Build a prompt (manually or via a future `kb.summary_picker` CLI):

```
你是明日方舟剧情考证助手。以下是事件 <event_id>《<event_name>》各章节的简要摘要。

<章节 idx="0" 名="…">…<一句话概要>…</一句话概要>…</章节>
…
<章节 idx="23" 名="…">…</章节>

待核查论断：
"<claim text>"

请列出最有可能包含该论断原文的章节 idx（最多 3 个），按可能性降序。
输出格式：<picks>idx1,idx2,idx3</picks>
```

Shell out to Gemini Flash via `libs/core/llm_clients.py` (cheap screening model — the picker doesn't need Pro's judgement, just semantic matching). Parse the picks. Fetch those stages' raw text.

### Step 5 — Verdict (1 Gemini Pro call)

Assemble whatever you gathered (cited chunk + grep-found stages + picker-found stages) into a pack, then ground the verdict:

```bash
# Option A: build a pack from scratch via source_pack (uses the existing ranker as a starting point)
.venv/bin/python -m scripts.kb.source_pack \
    --claim "<text>" \
    --char-id <id> \
    --max-stages 6 --max-stage-chars 16000 \
    > /tmp/pack.json

# Option B: hand-built pack (when you've already grep-ed the exact stages)
# write a JSON with the same schema as source_pack output, pulling just the stages you trust

# Then the verdict:
.venv/bin/python -m scripts.kb.audit_claim \
    --pack-file /tmp/pack.json \
    --claim "<text>" \
    --citation "<original citation str or empty>" \
    --llm cli --model gemini-3.1-pro-preview
```

Verdict comes back as JSON with `判断` / `证据` / `说明`. The `证据` is code-rechecked against the pack contents — if the LLM tries to quote something not in the pack, the rechecker flags it.

### Step 6 — Escalate or accept

| Outcome | What it means | Next move |
|---|---|---|
| **有依据** + evidence quote | Grounded. | Record, move on. |
| **无依据** + agent's pack covered the right stage (grep/citation hit) | Real wiki problem — hallucination or factual contradiction. | Record with confidence; surface to user. |
| **无依据** + pack assembled by picker only (no grep hits) | Could be real, could be picker miss. | Re-grep with broader phrases; if still 0 hits, the verdict stands. |
| **不确定** + `no in-pack support found` | Pack didn't reach the right stage. | Step 3 again with different phrases, or Step 4 with a bigger picker output, or bump `--max-stage-chars`. |
| **不确定** + partial evidence | Wiki collapsed two scenes / paraphrased. | Note the partial; record as "needs human" if borderline. |

A 无依据 verdict after a clean grep path (Step 3 hit, pack contained the hit-stage, LLM still says no) is the **highest-confidence** finding the skill produces — that's the failure mode the harness is built to catch.

## Output

Per claim, emit a JSON line to `tmp/audit/claims_<context_id>_<ts>.jsonl`:

```json
{
  "claim": "...",
  "context_id": "main_17",
  "citation": "（出自《相变临界》·《面向旷野呼号》）" ,
  "method_used": ["citation", "grep"],
  "evidence_stages": [{"event_id": "main_17", "stage_idx": 20, "stage_name": "面向旷野呼号"}],
  "verdict": "有依据",
  "evidence_quote": "Mon3tr:我好想你......",
  "llm_cost": {"gemini_flash_calls": 0, "gemini_pro_calls": 1},
  "notes": "grep on '我好想你' + '欢迎回来，凯尔希' both hit stage 20 → pack = stage 20 only → pro verdict"
}
```

A markdown summary can be aggregated from the jsonl after a batch run; one report per page is fine — same naming as `kb_audit_wiki` (`tmp/audit/<wiki_basename>_<ts>.md`).

## Worked example — claim #4 of main_17 (the case that broke the fixed pipeline)

**Claim:**
> 在代码转移成功的刹那，Mon3tr望着转储盒中微小的光芒，低声感慨：Mon3tr:真神奇啊。凯尔希和我，竟然也有过这么小的时候。当可露希尔按下确认键，屏幕上跃出"欢迎回来。凯尔希。"——创生舱缓缓打开：凯尔希:我...... Mon3tr:我好想你...... 博士:再一次，欢迎回来，凯尔希。

**Step 1 diagnosis:** no citation. Quoted dialogue lines: `Mon3tr:真神奇啊...`, `Mon3tr:我好想你...`, `凯尔希:我...`, `博士:再一次，欢迎回来，凯尔希。`. Rare phrases: `我好想你`, `欢迎回来，凯尔希`, `创生舱缓缓打开`, `转储盒中微小的光芒`.

**Step 2:** skipped.

**Step 3 grep:**
```
grep -rln "我好想你" kb/data/events/main_17/        → stage_20_244e5e.txt
grep -rln "欢迎回来，凯尔希" kb/data/events/main_17/  → stage_20_244e5e.txt
grep -rln "真神奇啊" kb/data/events/main_17/         → stage_19_0af9ff.txt
```

Two distinctive phrases hit stage 20 (the dialogue aftermath). One hit stage 19 (the lab setup). Pack should include **both** — claim arc spans the two stages.

**Step 4:** skipped.

**Step 5 verdict** with pack = `{stage_19, stage_20}`:
- Expected verdict: **有依据**, evidence quote from one of the dialogue lines on stage 20.
- Cost: 1 Gemini Pro call.

**Compare to fixed pipeline:** 1 Pro call wasted on a 无依据 verdict because the literal-overlap ranker scored stage 17/18/19 over stage 20. The skill recovers the right stage in 0 LLM calls and grounds the verdict in 1.

## When NOT to use this skill

- **Bulk per-page audits.** When you have 30+ claims across a wiki page and you want a uniform report, `kb_audit_wiki` is faster (no agentic loop overhead). Use this skill for the claims `kb_audit_wiki` flagged 不确定 / 无依据 — those are exactly where the literal-overlap ranker falls down.
- **Cross-page consistency probes.** That's `kb_consistency`.
- **Generating a wiki page from scratch.** That's `update-lore-wiki`.
- **Claims whose source isn't in the KB at all** (e.g. dev commentary, IP-specific Q&A). The skill can't recover what isn't there.

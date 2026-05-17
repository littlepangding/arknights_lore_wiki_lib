"""Deterministic entity layer (no LLM).

An *entity* is anything with a stable identity that lore points at:

- **Operators** — `entity_type="operator"`, `id` is the `char_id`. One
  row per `chars/<char_id>/manifest.json`. Aliases are the operator's
  `name` + `appellation` + any curated `char_alias.txt` lines (when the
  display name is unambiguous, mirroring `build_alias_inputs`).
- **Named non-operators** — `entity_type ∈ {npc, organization,
  location, group}`, `id` is `ent_<6hex>` from a sha256 of the
  canonical name (mirrors `get_simple_filename`'s sha fallback).
  Source: a curated override file at
  `<lore_wiki_path>/data/entities_curated.jsonl`. These are how 绩 /
  颉 / 神农 / 罗德岛 / 叙拉古 enter the graph — as real nodes, not
  failed operator resolutions.
- **Wiki-only NPCs** — `entity_type="npc"`, `source="auto_from_wiki"`,
  `id=ent_<6hex>` from the canonical `<名称>`. Auto-seeded by walking
  `<wiki>/data/char_v3/extended_char_*.txt`. The wiki stem itself is
  recorded as a surface alias so a caller passing
  `extended_char_zuo_jia` resolves to the same entity as one passing
  `作家`. Curated entries with the same name win (curation overrides).
- **Uncurated leftovers** — `entity_type="unknown"`, `id=ent_<6hex>`.
  Auto-seeded from `<关键人物>` surface names that no alias resolved.
  The caller supplies the unresolved-name map (already accumulated by
  `participants.build_char_to_events_summary`) — this module does not
  re-walk `kb/summaries/`. A `min_event_count` floor drops one-off
  mentions; the build report counts what was filtered. **Default is 2**
  (one-off summary names are usually wiki artifacts or LLM
  misattributions, not real recurring characters). Pass 1 via the
  `--min-event-count 1` CLI flag (or library kwarg) to keep singletons,
  e.g. for QA reports that want to inspect them. A later curation line
  in `entities_curated.jsonl` always promotes a name to a typed entity,
  regardless of event count.

What is *not* an entity: a `name:null` hint (e.g. "年口中会做饭的弟弟").
Hints stay `null` on a relation edge — never invent an id for them.

Output is `kb/data/entities.jsonl` (one JSON object per line; gitignored,
regenerable from game data + curated files). Row shape:

    {
      "id": "char_002_amiya" | "ent_<6hex>",
      "name": "<canonical name>",
      "entity_type": "operator" | "npc" | "organization" | "location"
                    | "group" | "unknown",
      "char_id": "<char_id>" | null,
      "appellation": "<codename>" | null,
      "aliases": ["<surface>", ...],
      "sources": ["character_table" | "char_alias.txt"
                  | "entities_curated.jsonl"
                  | "kb/summaries:<关键人物>", ...],
      // optional: "notes" (curated), "first_event_ids" (auto-seeded)
    }

Operator precedence: a curated entry whose `name` is already an
operator alias is dropped with a warning — the operator already covers
it. An auto-seed whose `name` is already a curated entity is dropped
silently (curation wins).
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Literal

from libs.core.bases import extract_tagged_contents
from libs.kb._io import atomic_write_text, invert_alias_lists

EntityType = Literal[
    "operator", "npc", "organization", "location", "group", "protagonist", "unknown"
]
# `operator` is the runtime sentinel for "this entity has a game-data
# `char_id`" — dispatchers in `source_pack` and the audit harness
# branch on it instead of literal-string compares. Don't rename without
# auditing for stray "operator" strings.
OPERATOR_TYPE: EntityType = "operator"
ENTITY_TYPES: tuple[EntityType, ...] = (
    OPERATOR_TYPE, "npc", "organization", "location", "group", "protagonist", "unknown",
)
# Curated entries may declare any of these. `operator` is reserved for
# rows seeded from `character_table` — a curator can't manually mint one.
# `protagonist` is the player avatar (博士); v1 has exactly one such entry.
_NON_OPERATOR_TYPES: frozenset[str] = frozenset(ENTITY_TYPES) - {OPERATOR_TYPE}


# Source labels that count as ground truth: rows from game-data tables
# (`character_table`) and rows committed by hand (`char_alias.txt`,
# `entities_curated.jsonl`). Everything else — wiki auto-seeds, summary
# `<关键人物>` discoveries — is navigation-only. Lives here because the
# vocabulary is set by the entity builders below; `source_pack` imports
# `is_ground_truth_source` so the trust-class set stays in one place.
GROUND_TRUTH_SOURCES: frozenset[str] = frozenset({
    "character_table",
    "char_alias.txt",
    "entities_curated.jsonl",
})


def is_ground_truth_source(label: str) -> bool:
    return label in GROUND_TRUTH_SOURCES


_ALIAS_SPLIT_CHARS = ";；、,，/|"
_ALIAS_SPLIT_TABLE = str.maketrans({c: "\n" for c in _ALIAS_SPLIT_CHARS})


def split_aliases(text: str) -> list[str]:
    """Tokenize a free-form alias string into individual aliases.

    Wiki / curator inputs use mixed delimiters: newlines, semicolons
    (both ASCII `;` and fullwidth `；`), `、`, `,` / `，`, `/`, `|`.
    The middle dot `·` is intentionally NOT split — it's used inside
    real names (`卡奇·叙光`, `阿洛伊泽·瓦西里耶夫娜·戈尔奇科娃`).

    Returns surfaces in first-seen order, stripped of surrounding
    whitespace, empties dropped, exact-duplicates dedup'd. Order
    matters for callers that present the first alias as canonical.
    """
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for tok in text.translate(_ALIAS_SPLIT_TABLE).splitlines():
        s = tok.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def synthetic_entity_id(name: str) -> str:
    """`ent_<6hex>` derived from sha256(utf-8(name)). Mirrors the
    `get_simple_filename` sha-fallback shape so the id space feels
    consistent. 6 hex = 16.7M space; collisions are negligible for the
    hundreds of named NPCs we'll ever seed."""
    h = hashlib.sha256(name.encode("utf-8")).hexdigest()[:6]
    return f"ent_{h}"


# --- operator rows -----------------------------------------------------


def _operator_aliases(
    mf: dict,
    curated_for_operators: dict[str, list[str]] | None,
    ambiguous_canonicals: set[str],
) -> list[str]:
    """`name` + `appellation` + curated aliases (only when the display
    name is unambiguous; otherwise attaching to a single owner is
    arbitrary — same rule as `build_alias_inputs`)."""
    seen: set[str] = set()
    out: list[str] = []
    for x in (mf.get("name"), mf.get("appellation")):
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    if curated_for_operators:
        nm = mf.get("name")
        if nm and nm not in ambiguous_canonicals:
            for alias in curated_for_operators.get(nm, []):
                if alias and alias not in seen:
                    seen.add(alias)
                    out.append(alias)
    return out


def build_operator_entities(
    char_manifests: dict[str, dict],
    curated_aliases: dict[str, list[str]] | None,
    ambiguous_canonicals: set[str],
) -> list[dict]:
    """One entity row per char. `sources` records whether the curated
    alias file contributed aliases to this row (so a downstream auditor
    can tell whether raw or enriched data backed the resolution)."""
    out: list[dict] = []
    for cid in sorted(char_manifests):
        mf = char_manifests[cid]
        aliases = _operator_aliases(mf, curated_aliases, ambiguous_canonicals)
        sources = ["character_table"]
        if (
            curated_aliases
            and mf.get("name") in curated_aliases
            and mf.get("name") not in ambiguous_canonicals
        ):
            sources.append("char_alias.txt")
        out.append(
            {
                "id": cid,
                "name": mf.get("name"),
                "entity_type": "operator",
                "char_id": cid,
                "appellation": mf.get("appellation"),
                "aliases": aliases,
                "sources": sources,
            }
        )
    return out


# --- curated overrides --------------------------------------------------


def parse_curated_entities_file(
    path: Path,
) -> tuple[list[dict], list[dict]]:
    """Parse `entities_curated.jsonl`. Returns `(entries, errors)`.

    A broken line is collected into `errors` (with `line_no` + reason)
    instead of killing the build — same posture as
    `parse_curated_alias_file` for `char_alias.txt`. Blank lines and
    `#`-comment lines are skipped.
    """
    entries: list[dict] = []
    errors: list[dict] = []
    if not path.is_file():
        return entries, errors
    for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            errors.append({"line_no": i, "raw": raw, "reason": f"invalid JSON: {e}"})
            continue
        if not isinstance(row, dict):
            errors.append({"line_no": i, "raw": raw, "reason": "not a JSON object"})
            continue
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append({"line_no": i, "raw": raw, "reason": "missing/empty `name`"})
            continue
        etype = row.get("entity_type", "unknown")
        if etype not in _NON_OPERATOR_TYPES:
            errors.append(
                {
                    "line_no": i,
                    "raw": raw,
                    "reason": (
                        f"entity_type {etype!r} not in "
                        f"{sorted(_NON_OPERATOR_TYPES)} "
                        "(operator rows come from character_table, not curation)"
                    ),
                }
            )
            continue
        entries.append({**row, "name": name.strip(), "entity_type": etype})
    return entries, errors


def build_curated_entities(
    curated_entries: list[dict],
    alias_to_char_ids: dict[str, list[str]],
) -> tuple[list[dict], list[dict]]:
    """Curated entries → entity rows. A curated entry whose `name` is
    already an operator alias is dropped with a warning (operator wins,
    by the same precedence rule the resolver uses today)."""
    rows: list[dict] = []
    warnings: list[dict] = []
    seen_ids: set[str] = set()
    for entry in curated_entries:
        name = entry["name"]
        if name in alias_to_char_ids:
            warnings.append(
                {
                    "name": name,
                    "reason": "matches an operator alias — curated entry dropped",
                    "operator_candidates": list(alias_to_char_ids[name]),
                }
            )
            continue
        eid = entry.get("id") or synthetic_entity_id(name)
        if eid in seen_ids:
            warnings.append(
                {
                    "name": name,
                    "reason": f"id collision on {eid}; later entry shadows earlier",
                }
            )
        seen_ids.add(eid)
        aliases_in = entry.get("aliases") or []
        seen_al: set[str] = set()
        deduped: list[str] = []
        for raw in [name, *aliases_in]:
            if not isinstance(raw, str):
                continue
            # Defensive: if a curator accidentally writes
            # `"aliases": ["A;B"]`, treat it the same as `["A", "B"]`.
            for a in split_aliases(raw):
                if a not in seen_al:
                    seen_al.add(a)
                    deduped.append(a)
        row = {
            "id": eid,
            "name": name,
            "entity_type": entry["entity_type"],
            "char_id": None,
            "appellation": entry.get("appellation"),
            "aliases": deduped,
            "sources": ["entities_curated.jsonl"],
        }
        if entry.get("notes"):
            row["notes"] = entry["notes"]
        rows.append(row)
    return rows, warnings


# --- wiki-page auto-seed (tier C) -------------------------------------


def _first_tag_body(text: str, tag: str) -> str | None:
    """First non-empty `<tag>body</tag>` body or None. Thin wrapper over
    `extract_tagged_contents` (which returns every match) so the wiki
    seeder doesn't `[0]`-index and strip in three places."""
    bodies = extract_tagged_contents(text, tag)
    if not bodies:
        return None
    body = bodies[0].strip()
    return body or None


def build_extended_char_entities(
    wiki_path: Path | None,
    *,
    alias_to_char_ids: dict[str, list[str]],
    curated_names: set[str],
    existing_ids: set[str],
) -> tuple[list[dict], list[dict]]:
    """Walk `<wiki_path>/data/char_v3/extended_char_*.txt` and seed one
    `entity_type='npc'` row per page. The wiki stem becomes a surface
    alias so resolvers can match `extended_char_zuo_jia` directly,
    alongside the canonical `<名称>` and any `<其他名称>` aliases.

    Operator collisions (`<名称>` is already an operator alias) and
    curated collisions (`<名称>` matches a curated entity) drop the wiki
    entry with a warning. Returns `(rows, warnings)` — same contract as
    `build_curated_entities`.
    """
    rows: list[dict] = []
    warnings: list[dict] = []
    if wiki_path is None:
        return rows, warnings
    char_v3 = Path(wiki_path) / "data" / "char_v3"
    if not char_v3.is_dir():
        return rows, warnings
    minted: set[str] = set(existing_ids)
    for p in sorted(char_v3.glob("extended_char_*.txt")):
        try:
            text = p.read_text(encoding="utf-8")
        except OSError as e:
            warnings.append({"path": str(p), "reason": f"read failed: {e}"})
            continue
        wiki_id = _first_tag_body(text, "ID") or p.stem
        name = _first_tag_body(text, "名称")
        if not name:
            warnings.append({"path": str(p), "reason": "missing <名称>"})
            continue
        if name in alias_to_char_ids:
            warnings.append({
                "name": name, "wiki_stem": wiki_id,
                "reason": "matches operator alias — wiki entity dropped",
            })
            continue
        if name in curated_names:
            warnings.append({
                "name": name, "wiki_stem": wiki_id,
                "reason": "covered by curated entity — wiki entity dropped",
            })
            continue
        eid = synthetic_entity_id(name)
        if eid in minted:
            warnings.append({
                "name": name, "wiki_stem": wiki_id,
                "reason": f"id collision on {eid}; existing entity wins",
            })
            continue
        minted.add(eid)
        aliases: list[str] = [name]
        for a in split_aliases(_first_tag_body(text, "其他名称") or ""):
            if a not in aliases:
                aliases.append(a)
        if wiki_id and wiki_id not in aliases:
            aliases.append(wiki_id)
        rows.append(
            {
                "id": eid,
                "name": name,
                "entity_type": "npc",
                "char_id": None,
                "appellation": None,
                "aliases": aliases,
                "sources": ["auto_from_wiki"],
                "wiki_stem": wiki_id,
            }
        )
    return rows, warnings


# --- auto-seeding from caller-supplied unresolved map ----------------


def invert_unresolved_by_event(
    unresolved_by_event: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Flip `participants.build_char_to_events_summary`'s
    `event_id -> [names]` output into the `name -> [event_ids]` view
    `build_entities` consumes. One pass over the existing accumulator;
    avoids re-reading any `kb/summaries/` files."""
    out: dict[str, set[str]] = defaultdict(set)
    for eid, names in unresolved_by_event.items():
        for n in names:
            out[n].add(eid)
    return {n: sorted(ev) for n, ev in sorted(out.items())}


def build_auto_seeded_entities(
    unresolved: dict[str, list[str]],
    curated_names: set[str],
    existing_ids: set[str],
    *,
    min_event_count: int = 2,
) -> tuple[list[dict], list[dict]]:
    """Promote each unresolved-name to an `entity_type="unknown"` entry,
    *unless* curation already covers it. `existing_ids` is consulted but
    not mutated — local de-dup tracks new auto-seed ids so two unresolved
    names that hash to the same `ent_<6hex>` don't both land.

    `min_event_count` (default 2) drops names that appear in fewer than
    N events. Filtered names are returned in the second tuple slot so
    the build report can surface them; they are *not* persisted to
    `entities.jsonl`. Default 2 trims one-off `<关键人物>` mentions —
    most are wiki artifacts or LLM misattributions. Pass 1 to keep
    every singleton (legacy behavior, useful for QA inspection); the
    curator can always hand-add a missing one via curation regardless.
    """
    rows: list[dict] = []
    filtered: list[dict] = []
    minted: set[str] = set()
    for name, evids in unresolved.items():
        if name in curated_names:
            continue
        if len(evids) < min_event_count:
            filtered.append({"name": name, "event_count": len(evids)})
            continue
        eid = synthetic_entity_id(name)
        if eid in existing_ids or eid in minted:
            # A curated entity with a different `name` happened to hash
            # to the same id, or a previous auto-seed already claimed
            # it. Drop the duplicate; the seen entity wins.
            continue
        minted.add(eid)
        rows.append(
            {
                "id": eid,
                "name": name,
                "entity_type": "unknown",
                "char_id": None,
                "appellation": None,
                "aliases": [name],
                "sources": ["kb/summaries:<关键人物>"],
                # Cap to a handful so the JSONL line doesn't blow up on
                # names that appear in dozens of summaries.
                "first_event_ids": evids[:5],
            }
        )
    return rows, filtered


# --- top-level builder + I/O ------------------------------------------


def build_entities(
    char_manifests: dict[str, dict],
    *,
    alias_to_char_ids: dict[str, list[str]],
    curated_aliases: dict[str, list[str]] | None = None,
    ambiguous_canonicals: set[str] | None = None,
    curated_entities_path: Path | None = None,
    unresolved_summary_names: dict[str, list[str]] | None = None,
    wiki_path: Path | None = None,
    min_event_count: int = 2,
) -> dict:
    """Build the full entity list. Returns a summary dict with the
    sorted `entities` plus counts/errors/warnings for the build report.

    `unresolved_summary_names` is the `{name -> [event_ids]}` view of
    `<关键人物>` surface names that didn't resolve through any alias.
    Pass `invert_unresolved_by_event(...)` over the dict already
    returned by `participants.build_char_to_events_summary` — that's
    cheaper than re-walking `kb/summaries/`.

    `wiki_path` (default: none) points at `arknights_lore_wiki/` so
    `build_extended_char_entities` can seed one `entity_type='npc'`
    row per `extended_char_*.txt` page. Absent → tier C is skipped and
    NPC wiki pages remain unresolvable by name.

    `min_event_count` (default 2) gates `build_auto_seeded_entities`.
    Default 2 drops one-off `<关键人物>` mentions — they are usually
    wiki artifacts. Pass 1 to keep every singleton (legacy behavior,
    useful for QA inspection); the filtered count surfaces in
    `auto_seed_filtered_count`.

    Sort order: operators first (by `char_id`), then non-operators by
    id. Stable across rebuilds since ids are deterministic."""
    ambiguous_canonicals = ambiguous_canonicals or set()
    unresolved = unresolved_summary_names or {}

    operator_rows = build_operator_entities(
        char_manifests, curated_aliases, ambiguous_canonicals
    )
    existing_ids: set[str] = {r["id"] for r in operator_rows}

    if curated_entities_path is not None:
        curated_entries, curated_errors = parse_curated_entities_file(
            curated_entities_path
        )
    else:
        curated_entries, curated_errors = [], []
    curated_rows, curated_warnings = build_curated_entities(
        curated_entries, alias_to_char_ids
    )
    for r in curated_rows:
        existing_ids.add(r["id"])

    curated_names = {r["name"] for r in curated_rows}

    # Tier C — wiki-only NPC pages. Curated entries with the same name
    # win, so build curated first and pass `curated_names` in.
    wiki_rows, wiki_warnings = build_extended_char_entities(
        wiki_path,
        alias_to_char_ids=alias_to_char_ids,
        curated_names=curated_names,
        existing_ids=existing_ids,
    )
    for r in wiki_rows:
        existing_ids.add(r["id"])

    # Tier D — unresolved <关键人物> names. Wiki seeds already claimed
    # whatever ids they hash to; auto-seed respects both curated names
    # and (via existing_ids) tier-C ids.
    wiki_names = {r["name"] for r in wiki_rows}
    auto_rows, auto_filtered = build_auto_seeded_entities(
        unresolved,
        curated_names | wiki_names,
        existing_ids,
        min_event_count=min_event_count,
    )

    entities = sorted(
        operator_rows + curated_rows + wiki_rows + auto_rows,
        key=lambda r: (0 if r["entity_type"] == "operator" else 1, r["id"]),
    )

    return {
        "entities": entities,
        "operator_count": len(operator_rows),
        "curated_count": len(curated_rows),
        "extended_char_count": len(wiki_rows),
        "auto_seeded_count": len(auto_rows),
        "auto_seed_filtered_count": len(auto_filtered),
        "auto_seed_filtered": auto_filtered,
        "curated_errors": curated_errors,
        "curated_warnings": curated_warnings,
        "extended_char_warnings": wiki_warnings,
        "unresolved_summary_name_count": len(unresolved),
    }


def write_entities_jsonl(path: Path, entities: list[dict]) -> None:
    """Atomic JSONL write — one row per line, trailing newline."""
    body = "\n".join(json.dumps(e, ensure_ascii=False) for e in entities) + "\n"
    atomic_write_text(path, body)


def load_entities(path: Path) -> list[dict]:
    """Read a JSONL entities file. Returns `[]` if missing (rather than
    raising) so a `kb_query` invocation against a pre-P-D build degrades
    cleanly to the empty list."""
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s:
            out.append(json.loads(s))
    return out


def build_entity_alias_index(entities: list[dict]) -> dict[str, list[str]]:
    """`alias -> [entity_id, ...]`. Multi-target rows encode ambiguity
    (`暮落` → both operators; same shape as the operator alias index).
    Used by `resolve_entity` to return Resolved | Ambiguous | Missing."""
    return invert_alias_lists(entities, id_field="id")

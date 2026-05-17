"""Pure-function retrieval API over the built KB.

Every function takes a `KB` (loaded indexes + manifest cache) as its
first arg and returns Python values. CLI wrappers in
`scripts/kb/query.py` print JSON; nothing in this module touches stdout.

The resolver returns a tagged sum (`Resolved | Ambiguous | Missing`)
rather than a plain `char_id`, because the corpus has 9 known duplicate
display names plus curated aliases that point at duplicate canonicals
— silently picking one would be a lie.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace as dc_replace
from pathlib import Path
from typing import Iterable, Literal, Optional

from libs.kb import cooccurrence as cooccurrence_mod
from libs.kb import entities as entities_mod
from libs.kb import indexer, paths
from libs.kb import relations as relations_mod
from libs.kb._io import read_json, read_json_or
from libs.kb.entities import ENTITY_TYPES, EntityType
from libs.kb.participants import AliasMode, Tier, TIERS, alias_mode, tier_at_least
from libs.kb.paths import Family, FAMILIES, Section, SECTIONS


SectionOrAll = Literal["profile", "voice", "archive", "skins", "modules", "all"]
EdgeSource = Literal["deterministic", "participant", "summary"]
SourceFilter = Literal["deterministic", "participant", "summary", "all"]
GrepScope = Literal["events", "chars", "summaries", "all"]

SOURCE_FILTERS: tuple[SourceFilter, ...] = (
    "deterministic",
    "participant",
    "summary",
    "all",
)
DEFAULT_MIN_TIER: Tier = "named"
GREP_SCOPES: tuple[GrepScope, ...] = ("events", "chars", "summaries", "all")
SECTIONS_OR_ALL: tuple[SectionOrAll, ...] = (
    "profile",
    "voice",
    "archive",
    "skins",
    "modules",
    "all",
)


# --- API dataclasses ---------------------------------------------------


@dataclass(frozen=True)
class EventMeta:
    event_id: str
    name: str
    entryType: str
    source_family: Family
    storyTxt_prefixes: tuple[str, ...]
    stages: tuple[dict, ...]
    total_length: int


@dataclass(frozen=True)
class CharMeta:
    char_id: str
    name: str
    appellation: str | None
    aliases: tuple[str, ...]
    nationId: str | None
    sections: tuple[Section, ...]
    storyset_count: int


@dataclass(frozen=True)
class Appearance:
    """One char ↔ (event, stage) edge. A single shape across the three
    layers so callers iterate without case-splitting:

    - `source="deterministic"` — from `char.storysets`. `story_set_name`
      set; `tier=None`; always passes any `--min-tier`. Ground truth.
    - `source="participant"` — from the cleaned stage text. `tier` ∈
      {`speaker`,`named`,`mentioned`}; `spoke_lines` / `mention_count` /
      `matched_aliases` set.
    - `source="summary"` — from a baked event summary's `<关键人物>`.
      *Event-scoped*: `stage_idx=None`. `tier="named"`; `matched_aliases`
      = the surface names the summary used.
    """

    char_id: str
    event_id: str
    stage_idx: int | None
    source: EdgeSource
    tier: Tier | None = None
    spoke_lines: int | None = None
    mention_count: int | None = None
    matched_aliases: tuple[str, ...] | None = None
    story_set_name: str | None = None
    # Workbench-rev-4 risk flags attached by `safe_appearances` (and only
    # by safe_appearances — `char_appearances` leaves this empty). One
    # known code today: `"single_cjk_alias"` (every matched alias was a
    # 1-char CJK surface, so the underlying narration count is
    # substring-prone — `年`/`今年`/`年幼`).
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class StorySetLink:
    storySetName: str
    storyTxt: str
    linked_event_id: str
    linked_stage_idx: int


@dataclass(frozen=True)
class Match:
    event_id: str | None
    stage_idx: int | None
    char_id: str | None
    section: Section | None
    line: str
    line_no: int
    snippet: str
    source: Literal["stage", "char_section", "event_summary"] = "stage"


# --- resolver sum type -------------------------------------------------


@dataclass(frozen=True)
class Resolved:
    char_id: str
    kind: Literal["resolved"] = "resolved"


@dataclass(frozen=True)
class Ambiguous:
    candidates: tuple[str, ...]
    kind: Literal["ambiguous"] = "ambiguous"


@dataclass(frozen=True)
class Missing:
    name: str
    kind: Literal["missing"] = "missing"


Resolution = Resolved | Ambiguous | Missing


# Entity resolver — mirrors `Resolution` but ranges over every entity
# (operator + curated NPC + auto-seeded unknown), not just operators.


@dataclass(frozen=True)
class ResolvedEntity:
    entity_id: str
    kind: Literal["resolved"] = "resolved"


@dataclass(frozen=True)
class AmbiguousEntity:
    candidates: tuple[str, ...]
    kind: Literal["ambiguous"] = "ambiguous"


@dataclass(frozen=True)
class MissingEntity:
    name: str
    kind: Literal["missing"] = "missing"


EntityResolution = ResolvedEntity | AmbiguousEntity | MissingEntity


# Unified name resolver — fan-out over operators, curated entities,
# wiki-only NPCs, and discovered names. Single entry point for any code
# that wants to accept a free-form name. Distinct from `resolve_entity`
# only in the resolved payload (carries `entity_type` so the caller can
# branch on tier without re-looking-up the row).


@dataclass(frozen=True)
class ResolvedName:
    entity_id: str
    entity_type: str  # operator | npc | organization | location | group | protagonist | unknown
    kind: Literal["resolved"] = "resolved"


@dataclass(frozen=True)
class AmbiguousName:
    candidates: tuple[str, ...]
    kind: Literal["ambiguous"] = "ambiguous"


@dataclass(frozen=True)
class MissingName:
    name: str
    kind: Literal["missing"] = "missing"


NameResolution = ResolvedName | AmbiguousName | MissingName


# Event resolver — same pattern, ranges over events.


@dataclass(frozen=True)
class ResolvedEvent:
    event_id: str
    kind: Literal["resolved"] = "resolved"


@dataclass(frozen=True)
class AmbiguousEvent:
    candidates: tuple[str, ...]
    kind: Literal["ambiguous"] = "ambiguous"


@dataclass(frozen=True)
class MissingEvent:
    name: str
    kind: Literal["missing"] = "missing"


EventResolution = ResolvedEvent | AmbiguousEvent | MissingEvent


# --- the loaded KB -----------------------------------------------------


@dataclass
class KB:
    root: Path
    summaries_root: Path | None
    events_by_family: dict[Family, list[str]]
    event_manifests: dict[str, dict]
    char_manifests: dict[str, dict]
    char_to_events_deterministic: dict[str, list[dict]]
    char_to_events_participant: dict[str, list[dict]]
    char_to_events_summary: dict[str, list[dict]]
    event_to_chars: dict[str, list[dict]]
    stage_table: list[dict]
    char_table: list[dict]
    alias_to_char_ids: dict[str, list[str]]
    # Resolver lookup precomputed at load time so per-call cost is O(1)
    # rather than O(chars). Built from name + appellation; the curated
    # alias index is layered on top in `resolve_operator_name`.
    direct_name_to_char_ids: dict[str, list[str]] = field(default_factory=dict)
    # Event name → event_ids (mostly 1:1; `起点` and `小队长` are the two
    # known multi-target collisions). Drives `resolve_event` so the
    # per-call cost stays O(1) when the audit engine calls it per claim.
    event_name_to_ids: dict[str, list[str]] = field(default_factory=dict)
    # Operator-family indexes for `char_alters`: `char_id_to_family` maps
    # each char's id to its slug root (`chen`); `char_family_members`
    # maps each root to its sorted member list (base + every alter).
    # Built once at load — Plan B's source_pack calls `char_alters` per
    # named entity per claim, so the lookup must be O(1).
    char_id_to_family: dict[str, str] = field(default_factory=dict)
    char_family_members: dict[str, list[str]] = field(default_factory=dict)
    # `entities` is the JSONL load; `entities_by_id` is a dict view
    # for O(1) `get`; `entity_alias_to_ids` is the resolver lookup for
    # `resolve_entity`. A build without an `entities.jsonl` on disk
    # loads as empty — the resolver degrades to `Missing` for every
    # query rather than failing.
    entities: list[dict] = field(default_factory=list)
    entities_by_id: dict[str, dict] = field(default_factory=dict)
    entity_alias_to_ids: dict[str, list[str]] = field(default_factory=dict)
    # Summary-source appearances for non-operator entities (curated NPCs,
    # the protagonist `ent_76be2e`, auto-seeded unknowns). Operator
    # appearances live in the char-keyed indexes above.
    entity_to_events_summary: dict[str, list[dict]] = field(default_factory=dict)
    # Co-occurrence: deterministic char-pair table. `relations`: typed
    # relation assertions (empty until the LLM bake runs). Both degrade
    # to `[]` when the file is absent — a pre-cooccurrence build still
    # loads cleanly.
    cooccurrence: list[dict] = field(default_factory=list)
    relations: list[dict] = field(default_factory=list)
    # Read-through caches for the hot disk-read paths the source_pack
    # builder hits per-claim. The audit orchestrator runs `build_source_pack`
    # ~N claims × ~M stages × ~handbook_files times against the same KB;
    # without caching that's thousands of cold reads per page audit.
    # Sentinel for "we tried and the file isn't there" is the empty tuple
    # below; missing key means "we haven't tried yet."
    _stage_text_cache: dict[tuple[str, int], Optional[str]] = field(default_factory=dict)
    _char_section_cache: dict[tuple[str, str], Optional[str]] = field(default_factory=dict)
    _card_cache: dict[str, Optional[dict]] = field(default_factory=dict)


def load_kb(
    kb_root: Path | str,
    summaries_root: Path | str | None = None,
) -> KB:
    """Load every index + manifest into memory once. Cheap (JSON only,
    no chunk text)."""
    root = Path(kb_root)
    sumroot = Path(summaries_root) if summaries_root else None

    events_by_family = read_json_or(
        paths.index_path(root, "events_by_family"), {f: [] for f in FAMILIES}
    )
    deterministic = read_json_or(
        paths.index_path(root, "char_to_events_deterministic"), {}
    )
    participant = read_json_or(
        paths.index_path(root, "char_to_events_participant"), {}
    )
    summary_edges = read_json_or(
        paths.index_path(root, "char_to_events_summary"), {}
    )
    event_to_chars = read_json_or(paths.index_path(root, "event_to_chars"), {})
    stage_table = read_json_or(paths.index_path(root, "stage_table"), [])
    char_table = read_json_or(paths.index_path(root, "char_table"), [])
    alias_index = read_json_or(
        paths.index_path(root, "char_alias"), {"alias_to_char_ids": {}}
    )

    event_manifests = indexer.load_event_manifests(root)
    char_manifests = indexer.load_char_manifests(root)

    direct = indexer.compute_name_to_char_ids(char_manifests)
    for cid, mf in char_manifests.items():
        ap = mf.get("appellation")
        if ap and cid not in direct.setdefault(ap, []):
            direct[ap].append(cid)

    event_name_to_ids: dict[str, list[str]] = {}
    for eid, ev in event_manifests.items():
        nm = ev.get("name")
        if nm:
            event_name_to_ids.setdefault(nm, []).append(eid)

    char_id_to_family: dict[str, str] = {}
    char_family_members: dict[str, list[str]] = {}
    for cid in char_manifests:
        family = _operator_slug_root(cid)
        if family is None:
            continue
        char_id_to_family[cid] = family
        char_family_members.setdefault(family, []).append(cid)
    for members in char_family_members.values():
        members.sort()

    ent_list = entities_mod.load_entities(paths.entities_jsonl_path(root))
    entities_by_id = {e["id"]: e for e in ent_list}
    entity_alias_index = entities_mod.build_entity_alias_index(ent_list)
    entity_summary = read_json_or(
        paths.index_path(root, "entity_to_events_summary"), {}
    )

    cooccur_rows = cooccurrence_mod.load_cooccurrence(
        paths.cooccurrence_jsonl_path(root)
    )
    relation_rows = relations_mod.load_relations(paths.relations_jsonl_path(root))

    return KB(
        root=root,
        summaries_root=sumroot,
        events_by_family=events_by_family,
        event_manifests=event_manifests,
        char_manifests=char_manifests,
        char_to_events_deterministic=deterministic,
        char_to_events_participant=participant,
        char_to_events_summary=summary_edges,
        event_to_chars=event_to_chars,
        stage_table=stage_table,
        char_table=char_table,
        alias_to_char_ids=alias_index.get("alias_to_char_ids", {}),
        direct_name_to_char_ids=direct,
        event_name_to_ids=event_name_to_ids,
        char_id_to_family=char_id_to_family,
        char_family_members=char_family_members,
        entities=ent_list,
        entities_by_id=entities_by_id,
        entity_alias_to_ids=entity_alias_index,
        entity_to_events_summary=entity_summary,
        cooccurrence=cooccur_rows,
        relations=relation_rows,
    )


# --- event browsing ----------------------------------------------------


def _event_meta(ev: dict) -> EventMeta:
    return EventMeta(
        event_id=ev["event_id"],
        name=ev["name"],
        entryType=ev["entryType"],
        source_family=ev["source_family"],
        storyTxt_prefixes=tuple(ev.get("storyTxt_prefixes", [])),
        stages=tuple(ev.get("stages", [])),
        total_length=ev.get("total_length", 0),
    )


def list_events(kb: KB, family: Family | None = None) -> list[EventMeta]:
    if family is None:
        evs = sorted(kb.event_manifests.values(), key=lambda e: e["event_id"])
    else:
        evs = [
            kb.event_manifests[eid]
            for eid in kb.events_by_family.get(family, [])
            if eid in kb.event_manifests
        ]
    return [_event_meta(e) for e in evs]


def list_families(kb: KB) -> dict[Family, int]:
    return {f: len(kb.events_by_family.get(f, [])) for f in FAMILIES}


def get_event(kb: KB, event_id: str) -> EventMeta | None:
    ev = kb.event_manifests.get(event_id)
    return _event_meta(ev) if ev else None


def get_stage_meta(kb: KB, event_id: str, stage_idx: int) -> dict | None:
    """Stage row from `event.json` (`name`, `avgTag`, `file`, `length`,
    `story_txt`). Returned as the raw dict so callers stay decoupled
    from `EventMeta`'s frozen-dataclass shape."""
    ev = kb.event_manifests.get(event_id)
    if not ev:
        return None
    for s in ev["stages"]:
        if s["idx"] == stage_idx:
            return s
    return None


def get_stage_text(kb: KB, event_id: str, stage_idx: int) -> str | None:
    """Cached read of the stage chunk's text. `None` for "no such stage"
    or "stage file missing"; the cache records the negative so the audit
    orchestrator doesn't re-stat the path per claim."""
    key = (event_id, stage_idx)
    if key in kb._stage_text_cache:
        return kb._stage_text_cache[key]
    s = get_stage_meta(kb, event_id, stage_idx)
    if not s:
        kb._stage_text_cache[key] = None
        return None
    p = paths.event_dir(kb.root, event_id) / s["file"]
    text = p.read_text(encoding="utf-8") if p.is_file() else None
    kb._stage_text_cache[key] = text
    return text


def read_char_section_cached(kb: KB, char_id: str, section: str) -> str | None:
    """Cached read of `chars/<id>/<section>.txt`. Same motivation as
    `get_stage_text` — `_collect_handbook` is called per-claim and reads
    the same files repeatedly. `None` for missing files."""
    key = (char_id, section)
    if key in kb._char_section_cache:
        return kb._char_section_cache[key]
    p = paths.char_section_path(kb.root, char_id, section)  # type: ignore[arg-type]
    text = p.read_text(encoding="utf-8") if p.is_file() else None
    kb._char_section_cache[key] = text
    return text


# --- character data ----------------------------------------------------


def _char_meta(mf: dict) -> CharMeta:
    return CharMeta(
        char_id=mf["char_id"],
        name=mf["name"],
        appellation=mf.get("appellation"),
        aliases=tuple(mf.get("aliases", [])),
        nationId=mf.get("nationId"),
        sections=tuple(mf.get("sections", [])),
        storyset_count=mf.get("storyset_count", 0),
    )


def list_chars(kb: KB, nation: str | None = None) -> list[CharMeta]:
    items = sorted(kb.char_manifests.values(), key=lambda c: c["char_id"])
    if nation is not None:
        items = [c for c in items if c.get("nationId") == nation]
    return [_char_meta(c) for c in items]


_CHAR_ID_ALTER_SUFFIX = re.compile(r"(\d+)$")


def _operator_slug_root(char_id: str) -> str | None:
    """Strip the alter-digit suffix off the slug part of a char_id.

    `char_010_chen` / `char_1013_chen2` / `char_1050_chen3` all reduce
    to `chen`. Returns None for any id that does not follow the
    `char_<digits>_<slug>` shape (curated NPCs and `extended_char_<sha>`
    placeholders don't have an operator family)."""
    parts = char_id.split("_", 2)
    if len(parts) < 3 or parts[0] != "char" or not parts[1].isdigit():
        return None
    return _CHAR_ID_ALTER_SUFFIX.sub("", parts[2])


def char_alters(kb: KB, char_id: str) -> list[CharMeta]:
    """Return the operator family — every char whose id shares the
    given char's slug root (i.e. base + every alter), including the
    input itself. Sorted by char_id. Empty list if the input is unknown
    or has no recognisable slug.

    Audit fix-up: the freestyle audit of `char_010_chen` discovered that
    `char_1050_chen3` (赤刃明霄陈) had its own archive paragraph quoted
    in the wiki, but the agent had no deterministic way to enumerate
    the family — this primitive makes the lookup explicit, so the
    citation parser can hand "the operator named 陈" to the audit
    engine and get all three id's back."""
    root = kb.char_id_to_family.get(char_id)
    if root is None:
        return []
    return [_char_meta(kb.char_manifests[cid]) for cid in kb.char_family_members[root]]


def resolve_event(kb: KB, name_or_id: str) -> EventResolution:
    """Resolve an event display name (`苦难摇篮`) or event_id (`main_7`)
    to an event_id. Direct event_id match wins; otherwise an exact match
    against `event.name` is tried via the precomputed `event_name_to_ids`
    index. Multiple-name hits produce Ambiguous (459/461 event names are
    unique today; the two known collisions are `起点` and `小队长`). No
    fuzzy / substring matching — the citation parser upstream is
    expected to strip wiki prefixes like `活动剧情/` before calling.

    Mirrors `resolve_operator_name`'s tagged-union contract so the agent
    can branch on `.kind` uniformly across resolvers."""
    if name_or_id in kb.event_manifests:
        return ResolvedEvent(event_id=name_or_id)
    candidates = kb.event_name_to_ids.get(name_or_id, [])
    if not candidates:
        return MissingEvent(name=name_or_id)
    if len(candidates) == 1:
        return ResolvedEvent(event_id=candidates[0])
    return AmbiguousEvent(candidates=tuple(sorted(candidates)))


def resolve_operator_name(kb: KB, name_or_alias: str) -> Resolution:
    """Resolve against (a) every char's `name` + `appellation` and
    (b) the curated alias index when present. Multi-target rows from
    either source produce `Ambiguous`; zero-target produces `Missing`.
    NPC / title / group lookups land in `Missing` — that's the
    documented v1 contract; the caller is expected to fall back to
    `grep_text`."""
    candidates: list[str] = []
    seen: set[str] = set()
    for src in (kb.direct_name_to_char_ids, kb.alias_to_char_ids):
        for cid in src.get(name_or_alias, []):
            if cid not in seen:
                seen.add(cid)
                candidates.append(cid)
    if not candidates:
        return Missing(name=name_or_alias)
    if len(candidates) == 1:
        return Resolved(char_id=candidates[0])
    return Ambiguous(candidates=tuple(candidates))


def get_char_section(
    kb: KB, char_id: str, section: SectionOrAll = "all"
) -> str | None:
    """`section='all'` concatenates every populated section file in the
    canonical SECTIONS order. Returns `None` if every requested file is
    absent."""
    if section == "all":
        parts: list[str] = []
        cdir = paths.char_dir(kb.root, char_id)
        for sec in SECTIONS:
            p = cdir / f"{sec}.txt"
            if p.is_file():
                parts.append(p.read_text(encoding="utf-8"))
        return "".join(parts) if parts else None
    p = paths.char_section_path(kb.root, char_id, section)  # type: ignore[arg-type]
    return p.read_text(encoding="utf-8") if p.is_file() else None


def char_storysets(kb: KB, char_id: str) -> list[StorySetLink]:
    p = paths.char_storysets_path(kb.root, char_id)
    if not p.is_file():
        return []
    return [StorySetLink(**row) for row in read_json(p)]


# --- cross-references --------------------------------------------------


def _appearance_from_row(
    char_id: str, event_id: str, row: dict, source: EdgeSource | None = None
) -> Appearance:
    """Build an `Appearance` from any of the three edge-row shapes —
    each carries only the fields its source populates, so `.get` covers
    the rest. `source` is taken from the row when present (the merged
    `event_to_chars` rows carry it) or supplied by the caller (the
    per-char indexes key the rows under one source)."""
    matched = row.get("matched_aliases")
    return Appearance(
        char_id=char_id,
        event_id=event_id,
        stage_idx=row.get("stage_idx"),
        source=source or row["source"],
        tier=row.get("tier"),
        spoke_lines=row.get("spoke_lines"),
        mention_count=row.get("mention_count"),
        matched_aliases=tuple(matched) if matched is not None else None,
        story_set_name=row.get("story_set_name"),
    )


def _passes(a: Appearance, source: SourceFilter, min_tier: Tier) -> bool:
    if source != "all" and a.source != source:
        return False
    # Deterministic (storyset) edges are ground truth — they always pass
    # any `--min-tier` regardless of having no participant tier.
    if a.source == "deterministic":
        return True
    return tier_at_least(a.tier, min_tier)


def _sort_key(a: Appearance) -> tuple:
    sidx = a.stage_idx
    return (a.event_id, 1 if sidx is None else 0, -1 if sidx is None else sidx, a.source)


def char_appearances(
    kb: KB,
    char_id: str,
    source: SourceFilter = "all",
    *,
    min_tier: Tier = DEFAULT_MIN_TIER,
) -> list[Appearance]:
    out: list[Appearance] = []
    for src_name, index in (
        ("deterministic", kb.char_to_events_deterministic),
        ("participant", kb.char_to_events_participant),
        ("summary", kb.char_to_events_summary),
    ):
        for r in index.get(char_id, []):
            a = _appearance_from_row(char_id, r["event_id"], r, src_name)
            if _passes(a, source, min_tier):
                out.append(a)
    out.sort(key=_sort_key)
    return out


# Warning code emitted by `safe_appearances` when a row's only matched
# aliases are single-CJK surfaces. The narration mention_count is then
# substring-prone (`年`/`今年`/`年幼`), so the audit engine should treat
# the row as low-evidence even when its tier looks high.
WARN_SINGLE_CJK_ALIAS = "single_cjk_alias"


def _all_single_cjk(matched_aliases: tuple[str, ...] | None) -> bool:
    """True iff `matched_aliases` exists and every surface is `cjk_single`
    (1 non-ASCII char). An empty / missing tuple is False — there is no
    single-CJK risk to flag if there was no narration match."""
    if not matched_aliases:
        return False
    return all(alias_mode(a) == "cjk_single" for a in matched_aliases)


def safe_appearances(
    kb: KB,
    char_id: str,
    *,
    include_narration: bool = False,
) -> list[Appearance]:
    """Curated cross-reference for the audit / source-pack flow.

    Defaults (the "safe" set, per the freestyle audit findings):
      - `source ∈ {deterministic, summary}` always pass (storyset edges
        are ground truth; summary edges are LLM-vetted at bake time).
      - `source = participant`: only `tier=speaker` rows pass.

    With `include_narration=True`, `participant` rows at `named` and
    `mentioned` tiers join — *except* when the row's matched aliases are
    all 1-char CJK surfaces (`年`, `黍`, `颉`). Those need `tier=speaker`
    to clear, full stop: `count ≥ 2` is defeated by Chinese substrings
    (`今年` / `年幼` / `年龄` each push `年`'s `mention_count` up by 1).

    Every surviving row whose only matched aliases were single-CJK gets
    a `warnings=("single_cjk_alias",)` overlay so downstream consumers
    can deprioritise the cite during grounding even when the row passed
    the tier check.

    The output preserves `char_appearances`'s sort order
    (`(event_id, stage_first, source)`)."""
    out: list[Appearance] = []
    for a in char_appearances(kb, char_id, source="all", min_tier="mentioned"):
        if a.source != "participant":
            out.append(a)  # storyset / summary edges are LLM- or storyset-vetted
            continue

        is_single_cjk = _all_single_cjk(a.matched_aliases)
        if a.tier != "speaker" and not (include_narration and not is_single_cjk):
            continue
        if is_single_cjk:
            a = dc_replace(a, warnings=(a.warnings or ()) + (WARN_SINGLE_CJK_ALIAS,))
        out.append(a)
    return out


def event_chars(
    kb: KB,
    event_id: str,
    source: SourceFilter = "all",
    *,
    min_tier: Tier = DEFAULT_MIN_TIER,
) -> list[Appearance]:
    out: list[Appearance] = []
    for row in kb.event_to_chars.get(event_id, []):
        a = _appearance_from_row(row["char_id"], event_id, row)
        if _passes(a, source, min_tier):
            out.append(a)
    return out


def stage_chars(
    kb: KB,
    event_id: str,
    stage_idx: int,
    source: SourceFilter = "all",
    *,
    min_tier: Tier = DEFAULT_MIN_TIER,
) -> list[Appearance]:
    """Tight scope: chars whose edge points at *this exact* stage. The
    event-scoped `summary` edges (`stage_idx is None`) never match."""
    return [
        a
        for a in event_chars(kb, event_id, source, min_tier=min_tier)
        if a.stage_idx == stage_idx
    ]


def group_by_event(appearances: Iterable[Appearance]) -> dict[str, list[Appearance]]:
    """Caller-side rollup: one entry per event_id with all appearances
    that point at that event."""
    out: dict[str, list[Appearance]] = {}
    for a in appearances:
        out.setdefault(a.event_id, []).append(a)
    return out


# --- free-text search --------------------------------------------------


def grep_text(
    kb: KB,
    pattern: str,
    scope: GrepScope = "all",
    *,
    regex: bool = False,
    snippet_len: int = 200,
) -> list[Match]:
    """Literal substring by default; opt into regex via `regex=True`.

    The fallback path is hit hardest by names that break naive regex
    (parens / hyphens / smart quotes in NPC and group names) — literal
    is the only safe default.
    """
    if scope not in GREP_SCOPES:
        raise ValueError(f"scope must be one of {GREP_SCOPES}, got {scope!r}")
    if regex:
        rx = re.compile(pattern)

        def line_matches(line: str) -> bool:
            return rx.search(line) is not None

        def file_could_match(body: str) -> bool:
            return rx.search(body) is not None

    else:

        def line_matches(line: str) -> bool:
            return pattern in line

        def file_could_match(body: str) -> bool:
            return pattern in body

    out: list[Match] = []
    if scope in ("events", "all"):
        for eid, ev in kb.event_manifests.items():
            event_dir = paths.event_dir(kb.root, eid)
            for s in ev["stages"]:
                p = event_dir / s["file"]
                if not p.is_file():
                    continue
                body = p.read_text(encoding="utf-8")
                if not file_could_match(body):
                    continue
                for i, line in enumerate(body.splitlines(), start=1):
                    if line_matches(line):
                        out.append(
                            Match(
                                event_id=eid,
                                stage_idx=s["idx"],
                                char_id=None,
                                section=None,
                                line=line,
                                line_no=i,
                                snippet=line[:snippet_len],
                            )
                        )
    if scope in ("chars", "all"):
        for cid in kb.char_manifests:
            cdir = paths.char_dir(kb.root, cid)
            for sec in SECTIONS:
                p = cdir / f"{sec}.txt"
                if not p.is_file():
                    continue
                body = p.read_text(encoding="utf-8")
                if not file_could_match(body):
                    continue
                for i, line in enumerate(body.splitlines(), start=1):
                    if line_matches(line):
                        out.append(
                            Match(
                                event_id=None,
                                stage_idx=None,
                                char_id=cid,
                                section=sec,
                                line=line,
                                line_no=i,
                                snippet=line[:snippet_len],
                                source="char_section",
                            )
                        )
    if scope in ("summaries", "all") and kb.summaries_root is not None:
        sum_events_dir = kb.summaries_root / "events"
        if sum_events_dir.is_dir():
            for p in sorted(sum_events_dir.glob("*.md")):
                eid = p.stem
                body = p.read_text(encoding="utf-8")
                if not file_could_match(body):
                    continue
                for i, line in enumerate(body.splitlines(), start=1):
                    if line_matches(line):
                        out.append(
                            Match(
                                event_id=eid,
                                stage_idx=None,
                                char_id=None,
                                section=None,
                                line=line,
                                line_no=i,
                                snippet=line[:snippet_len],
                                source="event_summary",
                            )
                        )
    return out


def get_card(kb: KB, char_id: str) -> dict | None:
    """Read the deterministic fact card for a char, or `None` if absent
    (e.g. an old build, or a char with no handbook entry). Read-through
    cached on the KB so callers that diff cards across many edges (e.g.
    `consistency.find_sibling_card_conflicts`) don't re-read the same
    file per edge."""
    if char_id in kb._card_cache:
        return kb._card_cache[char_id]
    card = read_json_or(paths.char_card_path(kb.root, char_id), None)
    kb._card_cache[char_id] = card
    return card


def event_stages(kb: KB, event_id: str) -> list[dict] | None:
    """Per-chapter listing for one event (idx / name / avgTag / length /
    file / story_txt), straight from the event manifest — so an agent can
    target one `<章节>` instead of reading the whole event."""
    ev = kb.event_manifests.get(event_id)
    if ev is None:
        return None
    return [
        {
            "idx": s["idx"],
            "name": s["name"],
            "avgTag": s.get("avgTag"),
            "length": s.get("length"),
            "file": s.get("file"),
            "story_txt": s.get("story_txt"),
        }
        for s in ev.get("stages", [])
    ]


# --- event summaries (LLM-derived; populated by Phase 5) --------------


def get_event_summary(kb: KB, event_id: str) -> str | None:
    if kb.summaries_root is None:
        return None
    p = paths.event_summary_path(kb.summaries_root, event_id)
    return p.read_text(encoding="utf-8") if p.is_file() else None


def search_summaries(
    kb: KB,
    query_str: str,
    *,
    limit: int = 10,
    snippet_len: int = 240,
) -> list[dict]:
    """Ranked search across baked event + stage summaries.

    The middle rung between `resolve_entity` (zero-context lookup) and
    `grep_text` (every line, every chunk). Splits the query on
    whitespace; each token is a literal substring. Score per event =
    sum of token occurrences across the event summary + every stage
    summary for that event. Returns the top `limit` events with one
    snippet pulled from the line whose token-hit count is highest.

    Empty / whitespace-only query returns `[]`. Missing
    `summaries_root` (i.e. Phase 5 hasn't run on this checkout)
    returns `[]` with no error — the agent can fall back to `grep`."""
    if kb.summaries_root is None:
        return []
    tokens = [t for t in query_str.split() if t]
    if not tokens:
        return []

    def _score_text(text: str) -> tuple[int, set[str], str | None]:
        total = 0
        matched: set[str] = set()
        best_line: str | None = None
        best_line_hits = 0
        for line in text.splitlines():
            line_hits = sum(line.count(t) for t in tokens)
            if line_hits == 0:
                continue
            total += line_hits
            for t in tokens:
                if t in line:
                    matched.add(t)
            if line_hits > best_line_hits:
                best_line_hits = line_hits
                best_line = line
        return total, matched, best_line

    sum_events_dir = kb.summaries_root / "events"
    if not sum_events_dir.is_dir():
        return []

    results: list[dict] = []
    for p in sorted(sum_events_dir.glob("*.md")):
        eid = p.stem
        body = p.read_text(encoding="utf-8")
        ev_hits, ev_matched, ev_snippet = _score_text(body)

        st_hits_total = 0
        st_snippet: str | None = None
        st_snippet_hits = 0
        st_dir = paths.event_stages_summary_dir(kb.summaries_root, eid)
        if st_dir.is_dir():
            for sp in sorted(st_dir.glob("*.md")):
                sbody = sp.read_text(encoding="utf-8")
                sh, sm, ssnip = _score_text(sbody)
                if sh == 0:
                    continue
                st_hits_total += sh
                ev_matched |= sm
                if ssnip is not None and sh > st_snippet_hits:
                    st_snippet_hits = sh
                    st_snippet = ssnip

        total_hits = ev_hits + st_hits_total
        if total_hits == 0:
            continue
        snippet = ev_snippet if ev_snippet is not None else st_snippet
        ev_meta = kb.event_manifests.get(eid) or {}
        results.append({
            "event_id": eid,
            "event_name": ev_meta.get("name"),
            "score": total_hits,
            "event_summary_hits": ev_hits,
            "stage_summary_hits": st_hits_total,
            "matched_tokens": sorted(ev_matched),
            "missing_tokens": sorted(set(tokens) - ev_matched),
            "snippet": (snippet or "")[:snippet_len],
        })

    results.sort(key=lambda r: (-r["score"], r["event_id"]))
    return results[:limit]


# --- entity layer -----------------------------------------------------


def resolve_entity(kb: KB, name_or_alias: str) -> EntityResolution:
    """Resolve a surface name against every entity (operator + curated
    NPC + auto-seeded unknown). Same Resolved | Ambiguous | Missing
    contract as `resolve_operator_name`, but the lookup covers named
    non-operators too — so `绩` or `罗德岛` can resolve once curated."""
    ids = kb.entity_alias_to_ids.get(name_or_alias, [])
    if not ids:
        return MissingEntity(name=name_or_alias)
    if len(ids) == 1:
        return ResolvedEntity(entity_id=ids[0])
    return AmbiguousEntity(candidates=tuple(ids))


def resolve_name(kb: KB, name_or_id: str) -> NameResolution:
    """Unified resolver for any free-form name or id (operator char_id,
    `ent_<6hex>`, wiki stem `extended_char_*`, surface name, alias).

    Resolution order:
      1. Direct entity_id hit (`char_002_amiya`, `ent_76be2e`).
      2. Alias lookup against `entity_alias_to_ids` — this covers
         operator names + appellations, curated NPC names + aliases,
         tier-C wiki `<名称>` + `<其他名称>` + the `extended_char_*`
         stem, and tier-D discovered `<关键人物>` surface names.

    Returned `Resolved` payload carries `entity_type` so the caller can
    branch on tier (operator → handbook pack; npc/organization/etc →
    dossier pack; unknown → appearances-only pack) without a second
    `get_entity` lookup.
    """
    row = kb.entities_by_id.get(name_or_id)
    if row is not None:
        return ResolvedName(
            entity_id=row["id"],
            entity_type=row.get("entity_type", "unknown"),
        )
    ids = kb.entity_alias_to_ids.get(name_or_id, [])
    if not ids:
        return MissingName(name=name_or_id)
    if len(ids) == 1:
        row = kb.entities_by_id.get(ids[0]) or {}
        return ResolvedName(
            entity_id=ids[0],
            entity_type=row.get("entity_type", "unknown"),
        )
    return AmbiguousName(candidates=tuple(ids))


def list_entities(
    kb: KB,
    entity_type: EntityType | None = None,
) -> list[dict]:
    """Every entity row, optionally filtered by `entity_type`. Same
    sort order kb_build wrote (operators first, then by id)."""
    if entity_type is None:
        return list(kb.entities)
    return [e for e in kb.entities if e["entity_type"] == entity_type]


def get_entity(kb: KB, entity_id: str) -> dict | None:
    """The full entity row, or `None` if no entity has that id."""
    return kb.entities_by_id.get(entity_id)


def get_entity_section(
    entity_id: str, section: str = "all", curated_root: Path | None = None
) -> str | None:
    """Read the hand-curated dossier file(s) at
    `kb/curated/chars/<entity_id>/<section>.md`. `section='all'` joins
    every present file in canonical order. Returns `None` if nothing
    found on disk. Operators don't have entries here — their data lives
    in `chars/<char_id>/` via `get_char_section`."""
    from libs.kb.paths import ENTITY_SECTIONS

    if section == "all":
        parts: list[str] = []
        for sec in ENTITY_SECTIONS:
            p = paths.entity_section_path(entity_id, sec, curated_root)
            if p.is_file():
                parts.append(p.read_text(encoding="utf-8"))
        return "\n".join(parts) if parts else None
    p = paths.entity_section_path(entity_id, section, curated_root)
    return p.read_text(encoding="utf-8") if p.is_file() else None


def entity_appearances(kb: KB, entity_id: str) -> list[dict]:
    """Summary-source appearances for a non-operator entity (the only
    edge layer non-operators have in v1). Returns `[]` when the id is
    unknown or has no recorded appearances."""
    return list(kb.entity_to_events_summary.get(entity_id, []))


# --- relation network -------------------------------------------------


def cooccurrence_for_char(
    kb: KB, char_id: str, limit: int | None = None
) -> list[dict]:
    """Pairs touching `char_id`, most-coupled first. Thin wrapper over
    :func:`cooccurrence.cooccurrence_for` for the CLI."""
    return cooccurrence_mod.cooccurrence_for(kb.cooccurrence, char_id, limit=limit)


def cooccurrence_top(kb: KB, limit: int = 50) -> list[dict]:
    """Top co-occurring pairs across the whole corpus."""
    return cooccurrence_mod.cooccurrence_top(kb.cooccurrence, limit=limit)


def cooccurrence_between(kb: KB, a: str, b: str) -> dict | None:
    """One pair's row, or `None` if they never co-occur."""
    return cooccurrence_mod.cooccurrence_between(kb.cooccurrence, a, b)


def relations_for_entity(kb: KB, entity_id: str) -> list[dict]:
    """All typed-relation assertions touching `entity_id`. Empty until
    the LLM relation bake has populated `relations.jsonl`."""
    return relations_mod.relations_for(kb.relations, entity_id)


def relations_between_entities(
    kb: KB, a: str, b: str, *, directed: bool = False
) -> list[dict]:
    """Typed relations between two entities. Undirected by default —
    matches `head=a tail=b` and `head=b tail=a` so the caller need not
    know the assertion direction."""
    return relations_mod.relations_between(kb.relations, a, b, directed=directed)


def list_relations(kb: KB, type_filter: str | None = None) -> list[dict]:
    """Every relation row, optionally filtered by `type`. Empty until
    the bake runs."""
    if type_filter is None:
        return list(kb.relations)
    return [r for r in kb.relations if r["type"] == type_filter]

"""Source pack — central evidence bundle for claim grounding.

Given a claim (and optional `char_id` or `entity_id` + wiki citation
string), assembles every piece of deterministic evidence the auditor
needs to verify the claim, into one JSON-serializable structure. The
auditor's LLM step (Plan B2) grounds *solely* against the pack — the
LLM is not allowed to "go look elsewhere," and its cited quote is
code-rechecked against the pack's lines before the verdict is
accepted.

`build_source_pack` dispatches on the anchor's entity tier:

  - **Operator** (`char_id=...` or `entity_id` resolves to an
    operator row): the original code path. `handbook` / `card` /
    `relation_hints` carry the dossier; `candidate_stages` is anchored
    on `safe_appearances` for the operator family.
  - **Non-operator** (`entity_id` resolves to npc / organization /
    location / group / protagonist / unknown): `candidate_stages` is
    anchored on the entity's appearance index
    (`entity_to_events_summary`); `curated_dossier` carries any
    sections present under `kb/curated/chars/<entity_id>/`;
    `entity_appearances` is the navigation index. `handbook` / `card`
    / `relation_hints` stay empty by design — non-operators have no
    game-data handbook to read.

What the pack contains, in order of trust:

  1. `claimed_source`   — the raw wiki cite string + best-effort parsed
                          hints + which of those hints resolved to an
                          actual artifact (event_id, char_id+section).
  2. `candidate_stages` — ranked raw `<章节>` chunks. Selection priority:
                          (a) stages reached via `claimed_source`;
                          (b) stages where `char_id` (or any alter) is
                              a `speaker`/`named` participant per
                              `safe_appearances`. Each stage is scored
                              by literal n-gram overlap with the claim
                              and capped at `max_stage_chars` chars.
                          Soft cap: `max_stages` stages, default 3.
  3. `handbook`         — `archive` / `profile` / `voice` sections for
                          `char_id` and every operator-family alter
                          (chen → chen2 → chen3). Lets the auditor cite
                          dossier-grounded claims.
  4. `card`             — the deterministic fact card if `char_id` is
                          set. Cheapest correctness anchor.
  5. `relation_hints`   — typed-relation rows touching `char_id`. The
                          current bake is `navigation_only` (no quote
                          field; see lore-accuracy-plan.md §rev-4) —
                          surfaces as a *lead*, never as a grounding
                          cite on its own.
  6. `unresolved`       — refs / surfaces the harness couldn't pin to
                          an artifact. The auditor surfaces these as
                          "consider curating" items.

Pure code, no LLM. Deterministic: same KB + same arguments → same
serialized pack (modulo `to_json_dict` field order, which Python
preserves as written here).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal, Optional, Union

from libs.kb import citations as cit
from libs.kb import paths
from libs.kb.entities import OPERATOR_TYPE, is_ground_truth_source
from libs.kb.citations import CitationHints, SENTENCE_TERMINATOR_RE
from libs.kb.query import (
    KB,
    ResolvedEvent,
    char_alters,
    get_card,
    get_stage_text,
    read_char_section_cached,
    relations_for_entity,
    resolve_event,
    safe_appearances,
)


DEFAULT_MAX_STAGES = 3
DEFAULT_MAX_STAGE_CHARS = 8000

# Sections the source-pack bundles for grounding. Superset of
# `paths.HANDBOOK_SECTIONS` (which the relation bake's source-hash keys
# on, and must stay stable). Module text lives in its own section file;
# excluding it would force `无依据` verdicts on module-resident claims
# (chen3 `赤霄乃意志之剑`, surtr `钦天司时`, etc.).
PACK_HANDBOOK_SECTIONS: tuple[str, ...] = paths.HANDBOOK_SECTIONS + ("modules",)


# --- dataclasses (JSON-serializable via `to_json_dict`) ------------------


@dataclass(frozen=True)
class ResolvedHint:
    """One row from `claimed_source.hints` — the parsed wiki cite plus
    whatever the resolver could pin it to. `resolution` is a dict so the
    JSON serializer keeps the shape literal; an unresolved hint carries
    `resolution=None` plus an `unresolved_reason` string."""

    raw: str
    kind: Optional[str]
    kind_surface: Optional[str]
    name: Optional[str]
    sub: Optional[str]
    notes: tuple[str, ...]
    resolution: Optional[dict]
    unresolved_reason: Optional[str]

    @classmethod
    def from_hints(
        cls,
        h: "CitationHints",
        resolution: Optional[dict],
        unresolved_reason: Optional[str],
    ) -> "ResolvedHint":
        """Lift a `CitationHints` plus resolution status into a
        `ResolvedHint`. Keeps the field mirror in one place so adding a
        slot to `CitationHints` doesn't silently desync the JSON pack."""
        return cls(
            raw=h.raw, kind=h.kind, kind_surface=h.kind_surface,
            name=h.name, sub=h.sub, notes=h.notes,
            resolution=resolution, unresolved_reason=unresolved_reason,
        )


@dataclass(frozen=True)
class ClaimedSourceParse:
    raw: str
    hints: tuple[ResolvedHint, ...]


@dataclass(frozen=True)
class StageRef:
    """One candidate stage chunk in the pack. `text` is verbatim — the
    LLM's grounding cite must match a line in here (Plan B2 enforces
    that). `truncated=True` means the original file exceeded
    `max_stage_chars` and was cut; the auditor flags the cite less
    confidently when this is set (the supporting line may have been
    dropped)."""

    event_id: str
    event_name: Optional[str]
    stage_idx: int
    stage_name: Optional[str]
    avg_tag: Optional[str]
    text: str
    line_count: int
    char_count: int
    truncated: bool
    selected_via: tuple[str, ...]
    overlap_score: int


@dataclass(frozen=True)
class HandbookSection:
    """One char-section chunk. `section` ∈ {"profile","archive","voice"}.
    Carries the whole section verbatim — handbook sections are small
    (median ~5KB, max ~30KB) so the cite-grounding flow can scan them
    directly without windowing."""

    char_id: str
    char_name: str
    section: str
    text: str
    line_count: int
    char_count: int


@dataclass(frozen=True)
class RelationHint:
    """One typed-relation row touching the pack's char. ``navigation_only``
    is True for ungrounded rows — the LLM must not cite an ungrounded
    relation row as evidence on its own. A grounded row (both
    ``source_section`` and ``quote`` set) arrives with
    ``navigation_only=False`` and may be quoted directly. The flag is
    derived by :func:`libs.kb.relations.is_grounded` at load time."""

    head: str
    type: str
    tail: Optional[str]
    tail_name: Optional[str]
    notes: Optional[str]
    source_section: Optional[str] = None
    quote: Optional[str] = None
    loc: Optional[str] = None
    confidence: Optional[Union[int, float, str]] = None
    navigation_only: bool = True


@dataclass(frozen=True)
class UnresolvedRef:
    surface: str
    context: str
    reason: str


# Non-operator dossier — populated only when the pack is anchored on a
# non-operator entity (tier B/C/D). For operators these stay empty and
# the `handbook` / `card` / `relation_hints` fields carry the dossier.


@dataclass(frozen=True)
class DossierSection:
    """One section of a curator-written dossier at
    `kb/curated/chars/<entity_id>/<section>.md` (the 博士 pattern). Same
    role as `HandbookSection` for operators — the LLM may quote the
    text directly as evidence."""

    entity_id: str
    entity_name: str
    section: str  # profile | archive | voice_about | ... (paths.ENTITY_SECTIONS)
    text: str
    line_count: int
    char_count: int


@dataclass(frozen=True)
class EntityAppearanceRef:
    """One row from `entity_to_events_summary`. `stage_idx=None` means
    the entity was named in the event-scoped summary `events/<id>.md`
    but didn't surface in any per-stage summary. Carries the surface
    aliases that matched so the LLM can see which name was used."""

    event_id: str
    event_name: Optional[str]
    stage_idx: Optional[int]
    tier: str  # "named" today; reserved for future tiers
    matched_aliases: tuple[str, ...]


@dataclass(frozen=True)
class SourcePack:
    claim: str
    char_id: Optional[str]
    char_name: Optional[str]
    char_aliases: tuple[str, ...]
    char_family: tuple[str, ...]
    claimed_source: Optional[ClaimedSourceParse]
    candidate_stages: tuple[StageRef, ...]
    handbook: tuple[HandbookSection, ...]
    card: Optional[dict]
    relation_hints: tuple[RelationHint, ...]
    unresolved: tuple[UnresolvedRef, ...]
    warnings: tuple[str, ...]
    budget: dict
    # Non-operator dossier — populated for tier B/C/D. Operators leave
    # these empty (their dossier lives in `handbook` + `card`).
    entity_id: Optional[str] = None
    entity_type: Optional[str] = None
    entity_name: Optional[str] = None
    entity_aliases: tuple[str, ...] = ()
    curated_dossier: tuple[DossierSection, ...] = ()
    entity_appearances: tuple[EntityAppearanceRef, ...] = ()
    # Provenance envelope. `entity_sources` is the verbatim `sources`
    # list from `entities.jsonl` (e.g. `character_table`,
    # `entities_curated.jsonl`, `auto_from_wiki`, `kb/summaries:<关键人物>`).
    # `entity_navigation_only` is the derived "don't treat as evidence"
    # flag — true for wiki-auto-seeds (tier C) and summary-discovered
    # unknowns (tier D); false for operators and curated entries. The
    # audit harness reads the flag to decide whether the entity itself
    # can ground a claim or only point at where to look.
    entity_sources: tuple[str, ...] = ()
    entity_navigation_only: bool = False
    # Event anchor — populated when the pack is built for a *story-wiki*
    # claim rather than a per-character claim. `event_id` + `event_name`
    # describe the event whose stages were ranked into `candidate_stages`;
    # all char/entity fields stay empty (story audits ground claims
    # against the event's raw stages, not a character dossier).
    event_id: Optional[str] = None
    event_name: Optional[str] = None


def to_json_dict(pack: SourcePack) -> dict:
    """Plain-dict view suitable for `json.dumps(..., ensure_ascii=False)`.
    Tuple fields become lists, dataclasses recurse — `asdict` does it
    in one pass."""
    return asdict(pack)


def from_json_dict(data: dict) -> SourcePack:
    """Inverse of `to_json_dict`. The gate flow freezes a pack to disk
    via `kb_source_pack`, the agent reviews it, then `kb_audit_claim
    --pack-file <path>` consumes *exactly* that pack — this is the
    round-trip. Lists become tuples; nested dicts become their
    dataclasses. Missing fields default to `None` / empty tuple /
    empty dict so an older pack format won't crash a new loader."""
    return SourcePack(
        claim=data["claim"],
        char_id=data.get("char_id"),
        char_name=data.get("char_name"),
        char_aliases=tuple(data.get("char_aliases") or ()),
        char_family=tuple(data.get("char_family") or ()),
        claimed_source=_parsed_from_dict(data.get("claimed_source")),
        candidate_stages=tuple(
            _stage_from_dict(s) for s in data.get("candidate_stages") or ()
        ),
        handbook=tuple(
            _handbook_from_dict(h) for h in data.get("handbook") or ()
        ),
        card=data.get("card"),
        relation_hints=tuple(
            _relation_hint_from_dict(r) for r in data.get("relation_hints") or ()
        ),
        unresolved=tuple(
            UnresolvedRef(**u) for u in data.get("unresolved") or ()
        ),
        warnings=tuple(data.get("warnings") or ()),
        budget=data.get("budget") or {},
        entity_id=data.get("entity_id"),
        entity_type=data.get("entity_type"),
        entity_name=data.get("entity_name"),
        entity_aliases=tuple(data.get("entity_aliases") or ()),
        curated_dossier=tuple(
            _dossier_section_from_dict(d) for d in data.get("curated_dossier") or ()
        ),
        entity_appearances=tuple(
            _entity_appearance_from_dict(a) for a in data.get("entity_appearances") or ()
        ),
        entity_sources=tuple(data.get("entity_sources") or ()),
        entity_navigation_only=bool(data.get("entity_navigation_only", False)),
        event_id=data.get("event_id"),
        event_name=data.get("event_name"),
    )


def _dossier_section_from_dict(d: dict) -> "DossierSection":
    return DossierSection(
        entity_id=d["entity_id"],
        entity_name=d["entity_name"],
        section=d["section"],
        text=d["text"],
        line_count=d["line_count"],
        char_count=d["char_count"],
    )


def _entity_appearance_from_dict(d: dict) -> "EntityAppearanceRef":
    return EntityAppearanceRef(
        event_id=d["event_id"],
        event_name=d.get("event_name"),
        stage_idx=d.get("stage_idx"),
        tier=d["tier"],
        matched_aliases=tuple(d.get("matched_aliases") or ()),
    )


def _parsed_from_dict(d: Optional[dict]) -> Optional[ClaimedSourceParse]:
    if d is None:
        return None
    return ClaimedSourceParse(
        raw=d["raw"],
        hints=tuple(_resolved_hint_from_dict(h) for h in d.get("hints") or ()),
    )


def _resolved_hint_from_dict(d: dict) -> ResolvedHint:
    return ResolvedHint(
        raw=d["raw"],
        kind=d.get("kind"),
        kind_surface=d.get("kind_surface"),
        name=d.get("name"),
        sub=d.get("sub"),
        notes=tuple(d.get("notes") or ()),
        resolution=d.get("resolution"),
        unresolved_reason=d.get("unresolved_reason"),
    )


def _stage_from_dict(d: dict) -> "StageRef":
    return StageRef(
        event_id=d["event_id"],
        event_name=d.get("event_name"),
        stage_idx=d["stage_idx"],
        stage_name=d.get("stage_name"),
        avg_tag=d.get("avg_tag"),
        text=d["text"],
        line_count=d["line_count"],
        char_count=d["char_count"],
        truncated=d["truncated"],
        selected_via=tuple(d.get("selected_via") or ()),
        overlap_score=d["overlap_score"],
    )


def _handbook_from_dict(d: dict) -> "HandbookSection":
    return HandbookSection(
        char_id=d["char_id"],
        char_name=d["char_name"],
        section=d["section"],
        text=d["text"],
        line_count=d["line_count"],
        char_count=d["char_count"],
    )


def _relation_hint_from_dict(d: dict) -> "RelationHint":
    return RelationHint(
        head=d["head"],
        type=d["type"],
        tail=d.get("tail"),
        tail_name=d.get("tail_name"),
        notes=d.get("notes"),
        source_section=d.get("source_section"),
        quote=d.get("quote"),
        loc=d.get("loc"),
        confidence=d.get("confidence"),
        navigation_only=d.get("navigation_only", True),
    )


# --- public API ---------------------------------------------------------


def build_source_pack(
    kb: KB,
    claim: str,
    *,
    char_id: Optional[str] = None,
    entity_id: Optional[str] = None,
    event_id: Optional[str] = None,
    citation: Optional[str] = None,
    max_stages: int = DEFAULT_MAX_STAGES,
    max_stage_chars: int = DEFAULT_MAX_STAGE_CHARS,
) -> SourcePack:
    """Assemble the evidence bundle for one claim.

    `char_id` anchors the pack to a specific operator (its alters too)
    so the right safe-appearances / handbook / card / relation rows
    land in the bundle. Leave unset for free-form Q&A grounding (the
    pack then carries only what `citation` + literal-overlap surfaces).

    `entity_id` (alternative to `char_id`) anchors the pack on any
    entity in the registry — operators included. When the resolved
    entity is `entity_type='operator'` the call routes through the
    `char_id` path with no behavior change. For non-operator tiers
    (curated NPCs / wiki-only / discovered) the pack carries
    `entity_appearances` + `curated_dossier` instead of handbook + card
    + relations (those stay empty for non-operators by design — there
    is no game-data handbook to read).

    `event_id` (alternative to `char_id` / `entity_id`) anchors the pack
    on a *story event* rather than a character. Used by the story-wiki
    audit: candidate stages come from this event's stages only, ranked
    by literal-overlap against the claim. Handbook / card / relations /
    dossier all stay empty — story claims ground against the event's
    raw stage text directly.

    `citation` is the wiki's raw `（出自…）` string (optional). Parsed
    best-effort; whatever resolves becomes a Priority-A candidate
    stage / handbook ref. Whatever doesn't is recorded in `unresolved`.

    Budget knobs: at most `max_stages` chunks in `candidate_stages`,
    each truncated to ≤`max_stage_chars` characters. Handbook /
    dossier sections are not budget-capped — they're small by design.
    """
    # Event anchor takes priority when explicitly set with no char/entity:
    # story audits route here directly. Char/entity always dominate so
    # mixing anchors (rare; defensive) keeps the existing character path.
    if event_id and not char_id and not entity_id:
        return _build_event_anchored_pack(
            kb, claim, event_id,
            citation=citation,
            max_stages=max_stages,
            max_stage_chars=max_stage_chars,
        )
    # `entity_id` dispatch: route operators to the existing char_id
    # path so callers can pass any entity_id uniformly. Non-operator
    # entities take the dedicated branch below; everything else stays
    # on the original code path so operator audits are byte-identical.
    if entity_id and not char_id:
        row = kb.entities_by_id.get(entity_id)
        if row is None:
            return _empty_pack_for_missing_entity(claim, entity_id)
        etype = row.get("entity_type")
        if etype == OPERATOR_TYPE:
            char_id = row.get("char_id") or entity_id
        else:
            return _build_non_operator_pack(
                kb, claim, row,
                citation=citation,
                max_stages=max_stages,
                max_stage_chars=max_stage_chars,
            )

    warnings: list[str] = []
    unresolved: list[UnresolvedRef] = []

    char_name, char_aliases, char_family = _char_context(kb, char_id, unresolved)

    claimed_source, citation_stages, citation_handbook_chars = _resolve_citation(
        kb, citation, char_id, char_family, unresolved
    )

    candidate_stages = _select_candidate_stages(
        kb,
        claim,
        citation_stages=citation_stages,
        char_id=char_id,
        char_family=char_family,
        max_stages=max_stages,
        max_stage_chars=max_stage_chars,
    )

    handbook = _collect_handbook(kb, char_id, char_family, citation_handbook_chars)

    card = get_card(kb, char_id) if char_id else None

    relation_hints = _collect_relation_hints(kb, char_id)

    budget = {
        "max_stages": max_stages,
        "max_stage_chars": max_stage_chars,
        "stages_emitted": len(candidate_stages),
        "stage_chars_emitted": sum(s.char_count for s in candidate_stages),
        "handbook_chars_emitted": sum(h.char_count for h in handbook),
    }

    # When the caller passed a `char_id` directly, surface it as the
    # entity_id too so the pack envelope is uniform (entity_id is set
    # for every successful pack, regardless of dispatch path).
    op_entity_id = char_id if char_id else None
    op_entity_type = OPERATOR_TYPE if char_id else None
    op_entity_sources: tuple[str, ...] = ()
    if char_id:
        row = kb.entities_by_id.get(char_id) or {}
        op_entity_sources = tuple(row.get("sources") or ())

    return SourcePack(
        claim=claim,
        char_id=char_id,
        char_name=char_name,
        char_aliases=char_aliases,
        char_family=char_family,
        claimed_source=claimed_source,
        candidate_stages=candidate_stages,
        handbook=handbook,
        card=card,
        relation_hints=relation_hints,
        unresolved=tuple(unresolved),
        warnings=tuple(warnings),
        budget=budget,
        entity_id=op_entity_id,
        entity_type=op_entity_type,
        entity_name=char_name,
        entity_aliases=char_aliases,
        entity_sources=op_entity_sources,
        entity_navigation_only=_entity_navigation_only(op_entity_type, op_entity_sources),
    )


# --- provenance / trust classification ----------------------------------


def _entity_navigation_only(entity_type: Optional[str], sources: tuple[str, ...]) -> bool:
    """True when an entity should be treated as a navigation lead, not
    as evidence. Operators (game-data backed) and curated entries
    (human-vetted) are evidence-quality. Wiki auto-seeds and summary-
    discovered unknowns are leads only — they may point at the right
    raw chunk but their existence/identity isn't itself audited."""
    if entity_type == OPERATOR_TYPE:
        return False
    if not sources:
        return True
    return not any(is_ground_truth_source(s) for s in sources)


# --- non-operator pack (tier B / C / D) ---------------------------------


def _empty_pack_for_missing_entity(claim: str, entity_id: str) -> SourcePack:
    """Return-shape preserving error path when the caller asked for a
    pack against an `entity_id` that isn't in the registry. The single
    unresolved row carries the surface for the auditor to surface."""
    return SourcePack(
        claim=claim,
        char_id=None,
        char_name=None,
        char_aliases=(),
        char_family=(),
        claimed_source=None,
        candidate_stages=(),
        handbook=(),
        card=None,
        relation_hints=(),
        unresolved=(UnresolvedRef(
            surface=entity_id, context="entity_id", reason="missing_entity",
        ),),
        warnings=(),
        budget={
            "max_stages": 0,
            "max_stage_chars": 0,
            "stages_emitted": 0,
            "stage_chars_emitted": 0,
            "handbook_chars_emitted": 0,
        },
        entity_id=entity_id,
        entity_type=None,
        entity_name=None,
        entity_aliases=(),
    )


def _build_non_operator_pack(
    kb: KB,
    claim: str,
    row: dict,
    *,
    citation: Optional[str],
    max_stages: int,
    max_stage_chars: int,
) -> SourcePack:
    """Pack for a tier-B/C/D entity (curated NPC / wiki-only / discovered).

    Stage pool is the entity's appearance index
    (`kb.entity_to_events_summary[entity_id]`) rather than operator
    safe-appearances. Overlap ranking + windowing reuses the operator
    helpers so the cite-grounding contract stays uniform across tiers.

    Handbook / card / relation_hints stay empty by design — non-
    operators have no game-data handbook to read. Curated dossier
    sections at `kb/curated/chars/<entity_id>/` are loaded when present
    (the 博士 pattern — `ent_76be2e/profile.md` etc.).

    `citation` is currently unused on the non-operator path — citation
    resolution is operator-anchored today. A future revision can wire
    `_resolve_citation` here once the cite vocabulary covers NPCs.
    """
    from libs.kb.query import get_entity_section  # local: avoid cycles
    from libs.kb.paths import ENTITY_SECTIONS

    entity_id = row["id"]
    entity_type = row.get("entity_type", "unknown")
    entity_name = row.get("name")
    entity_aliases = tuple(row.get("aliases") or ())

    warnings: list[str] = []
    unresolved: list[UnresolvedRef] = []

    # 1. Appearances — every summary edge for this entity.
    raw_apps = kb.entity_to_events_summary.get(entity_id, [])
    appearances: list[EntityAppearanceRef] = []
    for a in raw_apps:
        ev = kb.event_manifests.get(a["event_id"]) or {}
        appearances.append(EntityAppearanceRef(
            event_id=a["event_id"],
            event_name=ev.get("name"),
            stage_idx=a.get("stage_idx"),
            tier=a.get("tier", "named"),
            matched_aliases=tuple(a.get("matched_aliases") or ()),
        ))

    # 2. Candidate stages — overlap-rank the entity's stage-scoped
    #    appearances against the claim. Event-scoped rows (stage_idx
    #    is None) don't contribute stage chunks but stay in
    #    `entity_appearances` for navigation.
    tokens = _claim_tokens(claim)
    pattern = _compile_token_pattern(tokens)
    stage_keys: list[tuple[str, int]] = []
    seen_keys: set[tuple[str, int]] = set()
    for a in raw_apps:
        sidx = a.get("stage_idx")
        if sidx is None:
            continue
        key = (a["event_id"], sidx)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        stage_keys.append(key)

    # Materialize first, score by overlap_score on the windowed slice;
    # keep top-N by overlap then by deterministic order for stability.
    materialized: list[StageRef] = []
    for ev_id, sidx in stage_keys:
        ref = _materialize_stage(
            kb, ev_id, sidx, pattern, max_stage_chars,
            ("entity_appearance",),
        )
        if ref is not None:
            materialized.append(ref)
    materialized.sort(
        key=lambda r: (-r.overlap_score, r.event_id, r.stage_idx)
    )
    candidate_stages = tuple(materialized[:max_stages])

    # 3. Curated dossier — `kb/curated/chars/<entity_id>/*.md` when
    #    present. ENTITY_SECTIONS pins the canonical order.
    dossier: list[DossierSection] = []
    for section in ENTITY_SECTIONS:
        text = get_entity_section(entity_id, section)
        if text is None:
            continue
        dossier.append(DossierSection(
            entity_id=entity_id,
            entity_name=entity_name or entity_id,
            section=section,
            text=text,
            line_count=_line_count(text),
            char_count=len(text),
        ))

    budget = {
        "max_stages": max_stages,
        "max_stage_chars": max_stage_chars,
        "stages_emitted": len(candidate_stages),
        "stage_chars_emitted": sum(s.char_count for s in candidate_stages),
        "dossier_chars_emitted": sum(d.char_count for d in dossier),
    }

    entity_sources = tuple(row.get("sources") or ())
    return SourcePack(
        claim=claim,
        char_id=None,
        char_name=None,
        char_aliases=(),
        char_family=(),
        claimed_source=None,
        candidate_stages=candidate_stages,
        handbook=(),
        card=None,
        relation_hints=(),
        unresolved=tuple(unresolved),
        warnings=tuple(warnings),
        budget=budget,
        entity_id=entity_id,
        entity_type=entity_type,
        entity_name=entity_name,
        entity_aliases=entity_aliases,
        curated_dossier=tuple(dossier),
        entity_appearances=tuple(appearances),
        entity_sources=entity_sources,
        entity_navigation_only=_entity_navigation_only(entity_type, entity_sources),
    )


# --- event-anchored pack (story audit) ----------------------------------


def _build_event_anchored_pack(
    kb: KB,
    claim: str,
    event_id: str,
    *,
    citation: Optional[str],
    max_stages: int,
    max_stage_chars: int,
) -> SourcePack:
    """Pack for a story-wiki claim. The stage pool is the event's own
    stages (ranked by literal overlap against the claim). All char /
    entity fields stay empty — story claims ground against the event's
    raw stage text, not a character dossier.

    `citation` is currently unused on this path. Story-wiki citations
    are event-internal (`<剧情高光>` cites lines inside the same event),
    and the overlap ranker surfaces the right stage on its own. A
    future revision can wire stage-name parsing if the story-wiki
    cite vocabulary expands.
    """
    ev = kb.event_manifests.get(event_id)
    if ev is None:
        # Missing event — return a near-empty pack with the unresolved
        # surface so the orchestrator can flag it instead of crashing.
        return SourcePack(
            claim=claim, char_id=None, char_name=None,
            char_aliases=(), char_family=(),
            claimed_source=None, candidate_stages=(), handbook=(),
            card=None, relation_hints=(),
            unresolved=(UnresolvedRef(
                surface=event_id, context="event_id", reason="missing_event",
            ),),
            warnings=(), budget={
                "max_stages": max_stages,
                "max_stage_chars": max_stage_chars,
                "stages_emitted": 0,
                "stage_chars_emitted": 0,
            },
            event_id=event_id, event_name=None,
        )

    tokens = _claim_tokens(claim)
    pattern = _compile_token_pattern(tokens)
    materialized: list[StageRef] = []
    for s in ev.get("stages", []):
        ref = _materialize_stage(
            kb, event_id, s["idx"], pattern, max_stage_chars, ("event_stage",),
        )
        if ref is not None:
            materialized.append(ref)
    materialized.sort(key=lambda r: (-r.overlap_score, r.stage_idx))
    candidate_stages = tuple(materialized[:max_stages])

    budget = {
        "max_stages": max_stages,
        "max_stage_chars": max_stage_chars,
        "stages_emitted": len(candidate_stages),
        "stage_chars_emitted": sum(s.char_count for s in candidate_stages),
    }
    return SourcePack(
        claim=claim,
        char_id=None, char_name=None,
        char_aliases=(), char_family=(),
        claimed_source=None,
        candidate_stages=candidate_stages,
        handbook=(), card=None, relation_hints=(),
        unresolved=(), warnings=(), budget=budget,
        event_id=event_id,
        event_name=ev.get("name"),
    )


# --- internals ----------------------------------------------------------


def _char_context(
    kb: KB, char_id: Optional[str], unresolved: list[UnresolvedRef]
) -> tuple[Optional[str], tuple[str, ...], tuple[str, ...]]:
    """Surface the char's name + aliases + operator family. Push a
    `missing_char` row onto `unresolved` if the id isn't in the KB."""
    if not char_id:
        return None, (), ()
    mf = kb.char_manifests.get(char_id)
    if mf is None:
        unresolved.append(
            UnresolvedRef(surface=char_id, context="char_id", reason="missing_char")
        )
        return None, (), ()
    family = tuple(c.char_id for c in char_alters(kb, char_id))
    return mf.get("name"), tuple(mf.get("aliases", [])), family


# Section-name surfaces the citation parser leaves in `name` when the
# wiki wrote e.g. `（出自《基础档案》）`. Used both to recognize bare
# handbook cites and to map name → section file.
_NAME_TO_SECTION: dict[str, str] = {
    "基础档案": "archive",
    "客观履历": "archive",
    "晋升记录": "archive",
    "综合体检测试": "archive",
    "档案资料一": "archive",
    "档案资料二": "archive",
    "档案资料三": "archive",
    "档案资料四": "archive",
    "干员档案": "archive",
    "近期档案": "archive",
    "干员语音": "voice",
    "干员招聘文本": "profile",
    "招聘文本": "profile",
    "干员资料": "profile",
}

# When the cite carries a `干员档案` / `干员语音` / `干员资料` kind marker
# *with* an operator name (`（出自：干员档案/赤刃明霄陈）`), the marker
# tells us the section and the name tells us which char. The
# CitationHints' `kind_surface` is the original marker text.
_KIND_SURFACE_TO_SECTION: dict[str, str] = {
    "干员档案": "archive",
    "干员语音": "voice",
    "干员资料": "profile",
    "干员招聘文本": "profile",
    "干员模组": "modules",
    "模组": "modules",
}


CitationKind = Literal["anchored", "companion", "coarse"]


@dataclass(frozen=True)
class CitationStageRef:
    """One stage the citation resolution points at. Three kinds:

      - `"anchored"`  — the cite named this exact `(event_id, stage_idx)`
        and the selector takes it regardless of overlap.
      - `"companion"` — synthetic sibling of an anchored stage; emitted
        for every other stage in an anchored event so the claim's
        supporting line can be found when it lives elsewhere in the
        cited event (银灰 cites 雪山降临1101/降临 but the "最关键的
        还是'人'" line is in stage 10). Selector overlap-ranks these
        from the post-anchor budget.
      - `"coarse"`    — the cite resolved only to the parent event
        without an anchor; selector overlap-ranks within the event
        when there are more stages than fit the budget.
    """

    event_id: str
    stage_idx: int
    kind: CitationKind


def _resolve_citation(
    kb: KB,
    citation: Optional[str],
    char_id: Optional[str],
    char_family: tuple[str, ...],
    unresolved: list[UnresolvedRef],
) -> tuple[Optional[ClaimedSourceParse], list[CitationStageRef], set[str]]:
    """Parse the wiki cite, resolve each hint to a concrete artifact.

    Returns `(claimed_source, citation_stages, citation_handbook_chars)`:

      * `claimed_source` carries every hint with its resolution status.
      * `citation_stages` is a list of `CitationStageRef`. Anchored refs
        name a specific `(event_id, stage_idx)` and are always selected;
        un-anchored refs come from coarse `（出自：活动剧情/X）` citations
        that resolve to the whole event — the selector overlap-ranks
        those before filling the remaining budget.
      * `citation_handbook_chars` is char_ids whose handbook the pack
        should include because the cite pointed at one.
    """
    if not citation:
        return None, [], set()

    hints = cit.parse(citation)
    if not hints:
        return ClaimedSourceParse(raw=citation, hints=()), [], set()

    resolved_hints: list[ResolvedHint] = []
    citation_stages: list[CitationStageRef] = []
    citation_handbook_chars: set[str] = set()

    for h in hints:
        resolution, reason = _resolve_one_hint(kb, h, char_id, char_family)
        resolved_hints.append(ResolvedHint.from_hints(h, resolution, reason))
        if resolution is None:
            unresolved.append(
                UnresolvedRef(
                    surface=h.raw, context="claimed_source", reason=reason or "unresolved"
                )
            )
            continue
        if "event_id" in resolution and "stage_idx" in resolution:
            citation_stages.append(CitationStageRef(
                event_id=resolution["event_id"],
                stage_idx=resolution["stage_idx"],
                kind="anchored",
            ))
        elif "event_id" in resolution:
            ev = kb.event_manifests.get(resolution["event_id"])
            if ev:
                for s in ev["stages"]:
                    citation_stages.append(CitationStageRef(
                        event_id=resolution["event_id"],
                        stage_idx=s["idx"],
                        kind="coarse",
                    ))
        if "char_id" in resolution:
            citation_handbook_chars.add(resolution["char_id"])

    # For each event with at least one anchored stage, emit companions
    # for the event's other stages. Lets the LLM ground claim content
    # that happens elsewhere in the same cited event — the canonical
    # case is 银灰's `（出自：《雪山降临1101 - 降临》）` anchoring to
    # act46side stage 23 while the "最关键的还是'人'" support line is
    # in stage 10. Selection ranking is done later in
    # `_select_candidate_stages`.
    anchored_by_event: dict[str, set[int]] = {}
    for ref in citation_stages:
        if ref.kind == "anchored":
            anchored_by_event.setdefault(ref.event_id, set()).add(ref.stage_idx)
    for event_id, anchored_idxs in anchored_by_event.items():
        ev = kb.event_manifests.get(event_id)
        if not ev:
            continue
        for s in ev["stages"]:
            sidx = s["idx"]
            if sidx in anchored_idxs:
                continue
            citation_stages.append(CitationStageRef(
                event_id=event_id,
                stage_idx=sidx,
                kind="companion",
            ))

    return ClaimedSourceParse(raw=citation, hints=tuple(resolved_hints)), citation_stages, citation_handbook_chars


def _resolve_one_hint(
    kb: KB,
    h: CitationHints,
    char_id: Optional[str],
    char_family: tuple[str, ...],
) -> tuple[Optional[dict], Optional[str]]:
    """Map one parsed `CitationHints` to either a concrete artifact dict
    (event/stage/char/section) or `(None, reason)`. Tries, in order:

    1. handbook section — `name` matches a known section surface, or
       the citation `kind=char_section`. Anchored to `char_id` (or one
       of its alters) when the cite's `name` happens to match an alter's
       display name; otherwise just the section pointer.
    2. module — `kind=module` keeps `kind` and `name` but doesn't
       resolve to a stage. The pack still includes alter handbooks via
       `char_family`, which is where module text usually lives.
    3. event_stage / event_summary / unknown with a `name` — look up
       `name` via `resolve_event`; on success, optionally narrow by
       `sub` (substring against stage names).
    """
    if h.name and h.name in _NAME_TO_SECTION:
        section = _NAME_TO_SECTION[h.name]
        anchor = _pick_handbook_anchor(kb, char_id, char_family, h.name)
        if anchor:
            return {"char_id": anchor, "section": section, "section_name": h.name}, None
        return {"section": section, "section_name": h.name}, "no_char_anchor"

    if h.kind == "char_section":
        anchor = _pick_handbook_anchor(kb, char_id, char_family, h.name)
        section = _KIND_SURFACE_TO_SECTION.get(h.kind_surface or "")
        if anchor and h.name:
            row: dict = {"char_id": anchor, "section_name": h.name}
            if section:
                row["section"] = section
            return row, None
        # P2-1: a kind-only cite like `（出自：干员档案）` carries no
        # explicit `name`, but when the pack already has a `char_id` in
        # context the section *is* unambiguous — anchor to that char's
        # bundle so the pack pulls the right handbook section instead of
        # falling through to `char_section_no_anchor`.
        if section and char_id:
            return {"char_id": char_id, "section": section}, None
        return None, "char_section_no_anchor"

    if h.kind == "module":
        anchor = _pick_handbook_anchor(kb, char_id, char_family, h.name)
        if anchor:
            return {
                "char_id": anchor,
                "kind": "module",
                "section": "modules",
                "module_name": h.name,
            }, None
        return {
            "kind": "module",
            "section": "modules",
            "module_name": h.name,
        }, "no_char_anchor"

    if h.name:
        res = resolve_event(kb, h.name)
        if isinstance(res, ResolvedEvent):
            eid = res.event_id
            if h.sub:
                stage_idx = _resolve_stage_by_name(kb, eid, h.sub)
                if stage_idx is not None:
                    return {"event_id": eid, "stage_idx": stage_idx, "stage_name": h.sub}, None
                return {"event_id": eid, "sub_unmatched": h.sub}, "sub_no_match"
            return {"event_id": eid}, None
        if res.kind == "ambiguous":
            return None, "ambiguous_event"
        return None, "missing_event"

    return None, "no_name"


def _pick_handbook_anchor(
    kb: KB,
    char_id: Optional[str],
    char_family: tuple[str, ...],
    name: Optional[str],
) -> Optional[str]:
    """Prefer the char whose display name matches the cite's `name`
    (e.g. `赤刃明霄陈` → `char_1050_chen3`); fall back to the input
    `char_id`. Returns `None` if no candidate has the requested
    handbook section."""
    if name:
        for cid in char_family or ((char_id,) if char_id else ()):
            mf = kb.char_manifests.get(cid)
            if mf and mf.get("name") == name:
                return cid
    return char_id


def _resolve_stage_by_name(kb: KB, event_id: str, sub: str) -> Optional[int]:
    """`sub` from a wiki cite is the stage display name (or a prefix /
    operator-stage marker like `07下·乱局`). Match against the event
    manifest's stage `name` substrings; one hit → idx, otherwise None."""
    ev = kb.event_manifests.get(event_id)
    if not ev:
        return None
    hits = [s["idx"] for s in ev["stages"] if sub in (s.get("name") or "")]
    if len(hits) == 1:
        return hits[0]
    return None


# --- stage selection ---------------------------------------------------


# Content-token extractor for literal-overlap ranking. We score by:
#   - 3-char CJK n-grams (the wiki's claim text is mostly CJK)
#   - 2-char runs (when the run itself is exactly 2 chars — `阿米` etc.)
#   - 4+ char ASCII words (rare names like "Sticker", proper nouns)
# Why not 2-grams from longer runs: every 2-gram inside a 3-gram is
# already covered by the 3-gram; counting both inflates score for short
# repeated prefixes (`明日方` ⊃ `明日`, `日方`). Per Plan-B review pass.
# 1-char tokens are too noisy in CJK; 4-grams are sparse.
_CJK_RE = re.compile(r"[㐀-鿿]+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{3,}")

# 4+ char CJK substrings the ranker uses for rare-phrase scoring. 4 is
# specific enough to skip short common terms (人物 / 罗德 / 银灰) yet
# loose enough to catch named phrases like 最关键的 / 风雪过境.
_LONG_GRAM_LEN = 4


def _claim_long_grams(claim: str) -> tuple[str, ...]:
    """Distinct CJK 4-grams in the claim. Order-preserving so the rare-
    phrase pass is deterministic when two phrases tie on uniqueness."""
    grams: list[str] = []
    seen: set[str] = set()
    for run in _CJK_RE.findall(claim):
        if len(run) < _LONG_GRAM_LEN:
            continue
        for i in range(len(run) - _LONG_GRAM_LEN + 1):
            g = run[i : i + _LONG_GRAM_LEN]
            if g not in seen:
                seen.add(g)
                grams.append(g)
    return tuple(grams)


def _compile_long_gram_pattern(grams: tuple[str, ...]) -> Optional[re.Pattern]:
    """Single alternation over all 4-grams — one C-level scan per stage
    body instead of one Python-level `in` substring scan per gram. Cuts
    rarity-pass cost by ~5–10× on fat (≥20-stage) pools where multi-
    sentence claims yield ~25+ long-grams."""
    if not grams:
        return None
    return re.compile("|".join(re.escape(g) for g in grams))


def _claim_chunks(claim: str) -> tuple[str, ...]:
    """Sentence-level chunks for chunk-max overlap ranking. Returns ()
    for single-sentence claims so short claims fall through to legacy
    whole-claim-only scoring (no behaviour change)."""
    parts = [p.strip() for p in SENTENCE_TERMINATOR_RE.split(claim) if p.strip()]
    return tuple(parts) if len(parts) >= 2 else ()


def _claim_tokens(claim: str) -> frozenset[str]:
    tokens: set[str] = set()
    for run in _CJK_RE.findall(claim):
        if len(run) >= 3:
            for i in range(len(run) - 3 + 1):
                tokens.add(run[i : i + 3])
        elif len(run) == 2:
            tokens.add(run)
    tokens.update(w.lower() for w in _ASCII_WORD_RE.findall(claim))
    return frozenset(tokens)


def _compile_token_pattern(tokens: frozenset[str]) -> Optional[re.Pattern]:
    """Single regex disjunction over every token — `pattern.findall(text)`
    scans the body once instead of once-per-token. Longest tokens first
    so the alternation doesn't prefix-match a 2-gram inside a 3-gram.
    `IGNORECASE` so we don't have to `.lower()` every body per call —
    CJK characters are unaffected and the ASCII tokens are
    already-lowered in `_claim_tokens`."""
    if not tokens:
        return None
    parts = sorted((re.escape(t) for t in tokens), key=len, reverse=True)
    return re.compile("|".join(parts), re.IGNORECASE)


def _overlap_score(text: str, pattern: Optional[re.Pattern]) -> int:
    """Distinct-occurrence count via the precompiled disjunction. Skips
    the `_claim_tokens` substring-of-longer dedupe so the count reflects
    distinct matches rather than substring-overlap inflation."""
    if pattern is None or not text:
        return 0
    return len(pattern.findall(text))


def _safe_appearance_stages(
    kb: KB,
    char_id: Optional[str],
    char_family: tuple[str, ...],
    *,
    include_narration: bool = False,
) -> list[tuple[str, int]]:
    """Stages where the char (or any operator-family alter) appears at
    the safe-appearances default — speaker/storyset/summary; narration
    is excluded by default so we don't pull e.g. 年→今年 stages into
    the pack.

    With `include_narration=True`, `participant tier=named/mentioned`
    rows widen the pool — required when there's no citation guidance
    and the claim names events the char isn't a recorded speaker in.
    `safe_appearances` itself drops single-CJK narration rows (the
    `年→今年` false-positive class) before they reach us.

    Event-scoped summary edges (`stage_idx=None`) are expanded to every
    stage of the event so the literal-overlap ranker can still pick the
    right chapter."""
    out: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    ids = list(char_family) or ([char_id] if char_id else [])
    for cid in ids:
        for a in safe_appearances(kb, cid, include_narration=include_narration):
            if a.stage_idx is None:
                ev = kb.event_manifests.get(a.event_id)
                if ev:
                    for s in ev["stages"]:
                        key = (a.event_id, s["idx"])
                        if key not in seen:
                            seen.add(key)
                            out.append(key)
            else:
                key = (a.event_id, a.stage_idx)
                if key not in seen:
                    seen.add(key)
                    out.append(key)
    return out


def _select_candidate_stages(
    kb: KB,
    claim: str,
    *,
    citation_stages: list[CitationStageRef],
    char_id: Optional[str],
    char_family: tuple[str, ...],
    max_stages: int,
    max_stage_chars: int,
) -> tuple[StageRef, ...]:
    """Four-pass selection:

    Pass 1 (anchored citation stages, in citation order)
        — the cite resolved to a specific `(event_id, stage_idx)`. The
          wiki author named this exact stage as the source; surface it
          regardless of overlap so the LLM can confirm or refute.

    Pass 2 (event-companion stages, overlap-ranked within budget)
        — for each event with an anchored stage, the sibling stages
          (`event_companion=True` refs) compete by literal-overlap and
          fill `max_stages - len(anchored)` slots. Catches claim
          content that lives elsewhere in the same cited event when
          the anchored stage alone doesn't carry the supporting line
          (银灰 雪山降临1101/降临 → "最关键的还是'人'" lives in stage 10).
          Zero-overlap companions are skipped — those are just unrelated
          stages in the same event, equivalent to navigation noise.

    Pass 3 (coarse citation stages)
        — the cite resolved to an event without an in-event anchor. If
          the cited event has ≤ remaining budget stages we keep them
          all; when there are more than fit, overlap-rank within the
          cited event(s) and take top-K — first-N-in-event-order
          truncation would drop late-chapter evidence (a multi-stage
          event whose grounding stage is past stage 3).

    Pass 4 (safe_appearances stages, overlap-ranked)
        — fills the remaining slots with stages where `char_id` / an
          alter is at speaker / storyset / summary tier, ranked by
          literal overlap. Skips zero-overlap stages once we already
          have grounding (those are navigation noise).

    Ranking inside the overlap-ranked passes uses (in priority order)
    rare-phrase rarity, max single-chunk overlap, total overlap, and a
    deterministic-edge tiebreak. See `_score_pool` for details.

    A stage shows up at most once; `selected_via` carries every reason
    it qualified.
    """
    tokens = _claim_tokens(claim)
    pattern = _compile_token_pattern(tokens)
    long_grams = _claim_long_grams(claim)
    long_gram_pattern = _compile_long_gram_pattern(long_grams)
    chunks = _claim_chunks(claim)
    chunk_patterns = tuple(
        p for p in (_compile_token_pattern(_claim_tokens(c)) for c in chunks)
        if p is not None
    )

    selected: dict[tuple[str, int], StageRef] = {}
    deterministic_keys = _deterministic_stage_keys(kb, char_id, char_family)

    anchored = [r for r in citation_stages if r.kind == "anchored"]
    companions = [r for r in citation_stages if r.kind == "companion"]
    coarse = [r for r in citation_stages if r.kind == "coarse"]

    for ref_row in anchored:
        key = (ref_row.event_id, ref_row.stage_idx)
        if key in selected:
            selected[key] = _with_selected_via(selected[key], "citation_anchored")
            continue
        ref = _materialize_stage(
            kb, ref_row.event_id, ref_row.stage_idx, pattern, max_stage_chars,
            ("citation_anchored",),
        )
        if ref is not None:
            selected[key] = ref
        if len(selected) >= max_stages:
            break

    def _tags(roots: tuple[str, ...], key: tuple[str, int]) -> tuple[str, ...]:
        return roots + ("deterministic_edge",) if key in deterministic_keys else roots

    def _score_pool(keys: list[tuple[str, int]]) -> list[tuple[float, int, int, int, str, int]]:
        """Score each key on four signals (descending sort priority):

          1. **rarity** — sum of inverse-frequency weights for each claim
             4-gram in the stage. A 4-gram in N pool stages contributes
             1/N to each container, so unique 4-grams dominate but
             partial-uniqueness (e.g. shared by 2 stages) still wins
             over broad pool-wide phrases.
          2. **max_chunk** — max overlap against any single sentence-
             chunk of the claim. Lets a stage that strongly grounds one
             fact beat a stage that weakly mentions all facts in a
             multi-sentence claim. Zero for single-sentence claims.
          3. **total** — whole-claim 3-gram overlap (legacy signal).
          4. **det_bonus** — tiebreak prior for deterministic-edge
             stages so KB-known appearances rank above incidental
             literal matches when other signals tie.
        """
        rows: list[tuple[str, int, str]] = []
        for eid, sidx in keys:
            text = get_stage_text(kb, eid, sidx)
            if text is None:
                continue
            rows.append((eid, sidx, text))

        rarity: dict[tuple[str, int], float] = {}
        if long_gram_pattern is not None and len(rows) > 1:
            # One regex pass per stage finds every claim 4-gram hit; bucket
            # by gram then weight by inverse stage-frequency.
            hits_by_gram: dict[str, list[tuple[str, int]]] = {}
            for eid, sidx, text in rows:
                for gram in set(long_gram_pattern.findall(text)):
                    hits_by_gram.setdefault(gram, []).append((eid, sidx))
            for gram_hits in hits_by_gram.values():
                weight = 1.0 / len(gram_hits)
                for key in gram_hits:
                    rarity[key] = rarity.get(key, 0.0) + weight

        out: list[tuple[float, int, int, int, str, int]] = []
        for eid, sidx, text in rows:
            total = _overlap_score(text, pattern)
            max_chunk = max(
                (_overlap_score(text, cp) for cp in chunk_patterns),
                default=0,
            )
            rare = rarity.get((eid, sidx), 0.0)
            det_bonus = 1 if (eid, sidx) in deterministic_keys else 0
            out.append((rare, max_chunk, total, det_bonus, eid, sidx))
        out.sort(key=lambda r: (-r[0], -r[1], -r[2], -r[3], r[4], r[5]))
        return out

    def _fill_from_pool(
        pool_keys: list[tuple[str, int]], tag_roots: tuple[str, ...],
    ) -> None:
        """Score keys, dedup against `selected`, take top-K by the
        composite ordering from `_score_pool` until the budget is full.
        A stage with `total == 0` is skipped once anything is selected
        — those are navigation noise."""
        if not pool_keys or len(selected) >= max_stages:
            return
        unique: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()
        for key in pool_keys:
            if key in selected or key in seen:
                continue
            seen.add(key)
            unique.append(key)
        for _rarity, _chunk, total, _det, eid, sidx in _score_pool(unique):
            if len(selected) >= max_stages:
                break
            if total == 0 and len(selected) > 0:
                break
            key = (eid, sidx)
            ref = _materialize_stage(
                kb, eid, sidx, pattern, max_stage_chars, _tags(tag_roots, key),
            )
            if ref is not None:
                selected[key] = ref

    _fill_from_pool(
        [(r.event_id, r.stage_idx) for r in companions],
        ("citation_event_companion",),
    )

    if coarse and len(selected) < max_stages:
        remaining = max_stages - len(selected)
        coarse_keys: list[tuple[str, int]] = []
        seen_coarse: set[tuple[str, int]] = set()
        for r in coarse:
            key = (r.event_id, r.stage_idx)
            if key in selected or key in seen_coarse:
                continue
            seen_coarse.add(key)
            coarse_keys.append(key)
        # When all cited stages fit, keep them all — preserves legacy
        # behaviour for short events. When they don't, overlap-rank so
        # late-chapter evidence isn't lost to event-order truncation.
        if len(coarse_keys) > remaining:
            ranked = _score_pool(coarse_keys)
            coarse_keys = [(eid, sidx) for _ra, _c, _t, _d, eid, sidx in ranked[:remaining]]
        for key in coarse_keys:
            ref = _materialize_stage(
                kb, key[0], key[1], pattern, max_stage_chars,
                _tags(("citation_event",), key),
            )
            if ref is not None:
                selected[key] = ref
            if len(selected) >= max_stages:
                break

    # With no citation guidance resolved, broaden the safe-appearances
    # pool to include `participant tier=named/mentioned` rows. The
    # citation-less prose case (multi-fact 详细介绍 paragraphs) names
    # events the char isn't a recorded speaker in; the default narrow
    # pool would exclude those events entirely. `narration_broadened`
    # is an annotation tag, orthogonal to the `safe_appearances` bucket
    # tag — both pools sort together at the final selected_via tier.
    broaden_narration = not citation_stages
    safe_tags: tuple[str, ...] = ("safe_appearances",)
    if broaden_narration:
        safe_tags = safe_tags + ("narration_broadened",)
    _fill_from_pool(
        _safe_appearance_stages(
            kb, char_id, char_family, include_narration=broaden_narration,
        ),
        safe_tags,
    )

    out = list(selected.values())
    out.sort(key=lambda s: (
        "citation_anchored" not in s.selected_via,
        "citation_event_companion" not in s.selected_via,
        "citation_event" not in s.selected_via,
        "safe_appearances" not in s.selected_via,
        -s.overlap_score,
        s.event_id,
        s.stage_idx,
    ))
    return tuple(out)


def _deterministic_stage_keys(
    kb: KB,
    char_id: Optional[str],
    char_family: tuple[str, ...],
) -> set[tuple[str, int]]:
    """Stages reached by deterministic edges (storyset participation)
    for the target char or any family alter. Used as a tiebreak prior
    when overlap ranks coarse-citation stages — KB-known appearances
    rank above incidental literal matches when both score equal.
    Empty set if no `char_id` is set."""
    ids = list(char_family) or ([char_id] if char_id else [])
    out: set[tuple[str, int]] = set()
    for cid in ids:
        for r in kb.char_to_events_deterministic.get(cid, []):
            sidx = r.get("stage_idx")
            if sidx is None:
                ev = kb.event_manifests.get(r["event_id"])
                if ev:
                    for s in ev["stages"]:
                        out.add((r["event_id"], s["idx"]))
            else:
                out.add((r["event_id"], sidx))
    return out


def _with_selected_via(ref: StageRef, extra: str) -> StageRef:
    if extra in ref.selected_via:
        return ref
    return replace(ref, selected_via=ref.selected_via + (extra,))


def _line_count(text: str) -> int:
    """Number of lines a `text` body contains (1 for a one-liner with
    no trailing newline; 0 for empty)."""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def _select_window(
    text: str, pattern: Optional[re.Pattern], max_chars: int
) -> tuple[str, bool, int]:
    """Pick the highest-overlap `max_chars` window of `text`. Returns
    `(window, truncated, score)` — the score of the kept window so
    callers don't re-scan to learn what we already computed.

    Why windowing: a long stage with the supporting line at the end
    would lose its evidence to head-truncation (`text[:max_chars]`).
    We scan every quarter-window step, score, and slice the best.

    The candidate-start sweep includes the *end-aligned* window
    (`len(text) - max_chars`) when it isn't already a multiple of the
    step, so a best-evidence span anchored at the very tail of a long
    chunk isn't missed."""
    if len(text) <= max_chars:
        return text, False, _overlap_score(text, pattern)
    step = max(1, max_chars // 4)
    last_start = len(text) - max_chars
    starts = list(range(0, last_start + 1, step))
    if starts[-1] != last_start:
        starts.append(last_start)
    best_score = -1
    best_start = 0
    for start in starts:
        score = _overlap_score(text[start : start + max_chars], pattern)
        if score > best_score:
            best_score = score
            best_start = start
    return text[best_start : best_start + max_chars], True, best_score


def _materialize_stage(
    kb: KB,
    event_id: str,
    stage_idx: int,
    pattern: Optional[re.Pattern],
    max_stage_chars: int,
    selected_via: tuple[str, ...],
) -> Optional[StageRef]:
    """Read the stage chunk; window to `max_stage_chars` around the
    highest-overlap region; score the kept slice. Returns `None` if
    the chunk is missing (a stale manifest entry — the auditor should
    re-build the KB)."""
    full = get_stage_text(kb, event_id, stage_idx)
    if full is None:
        return None
    text, truncated, score = _select_window(full, pattern, max_stage_chars)

    ev = kb.event_manifests.get(event_id) or {}
    stage_name: Optional[str] = None
    avg_tag: Optional[str] = None
    for s in ev.get("stages", []):
        if s["idx"] == stage_idx:
            stage_name = s.get("name")
            avg_tag = s.get("avgTag")
            break

    return StageRef(
        event_id=event_id,
        event_name=ev.get("name"),
        stage_idx=stage_idx,
        stage_name=stage_name,
        avg_tag=avg_tag,
        text=text,
        line_count=_line_count(text),
        char_count=len(text),
        truncated=truncated,
        selected_via=selected_via,
        overlap_score=score,
    )


# --- handbook + card + relations --------------------------------------


def _collect_handbook(
    kb: KB,
    char_id: Optional[str],
    char_family: tuple[str, ...],
    extra_chars: set[str],
) -> tuple[HandbookSection, ...]:
    """Read `profile` / `archive` / `voice` for every relevant char id.
    The union of `char_family` (when set) and any extra chars surfaced
    by `_resolve_citation`. Sections are emitted in canonical
    `HANDBOOK_SECTIONS` order, one entry per (char_id, section)."""
    char_ids: list[str] = []
    seen: set[str] = set()
    for cid in (char_family or ((char_id,) if char_id else ())) + tuple(sorted(extra_chars)):
        if cid and cid not in seen:
            seen.add(cid)
            char_ids.append(cid)

    out: list[HandbookSection] = []
    for cid in char_ids:
        mf = kb.char_manifests.get(cid)
        if mf is None:
            continue
        name = mf.get("name") or cid
        for sec in PACK_HANDBOOK_SECTIONS:
            text = read_char_section_cached(kb, cid, sec)
            if not text or not text.strip():
                continue
            out.append(
                HandbookSection(
                    char_id=cid,
                    char_name=name,
                    section=sec,
                    text=text,
                    line_count=_line_count(text),
                    char_count=len(text),
                )
            )
    return tuple(out)


def _collect_relation_hints(kb: KB, char_id: Optional[str]) -> tuple[RelationHint, ...]:
    """Typed-relation rows touching the char's entity id. The relations
    layer keys on entity_id (≡ char_id for operators), so a direct
    `relations_for_entity` call suffices. Each row's ``navigation_only``
    flag was stamped at load time by the relations loader based on
    evidence presence; ``_relation_hint_from_dict`` carries it through
    so a grounded row arrives False and the audit prompt may surface
    its `quote` / `source_section`."""
    if not char_id:
        return ()
    return tuple(_relation_hint_from_dict(r) for r in relations_for_entity(kb, char_id))

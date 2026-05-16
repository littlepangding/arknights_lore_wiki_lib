"""Source pack — central evidence bundle for claim grounding.

Given a claim (and optional `char_id` + wiki citation string), assembles
every piece of deterministic evidence the auditor needs to verify the
claim, into one JSON-serializable structure. The auditor's LLM step
(Plan B2) grounds *solely* against the pack — the LLM is not allowed
to "go look elsewhere," and its cited quote is code-rechecked against
the pack's lines before the verdict is accepted.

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
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from libs.kb import citations as cit
from libs.kb import paths
from libs.kb.citations import CitationHints
from libs.kb.query import (
    KB,
    ResolvedEvent,
    char_alters,
    get_card,
    get_stage_text,
    relations_for_entity,
    resolve_event,
    safe_appearances,
)


DEFAULT_MAX_STAGES = 3
DEFAULT_MAX_STAGE_CHARS = 8000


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
    """One typed-relation row touching the pack's char. `navigation_only`
    is always True until the relation bake re-runs with a `quote` field
    — the LLM must not cite a relation row as evidence on its own."""

    head: str
    type: str
    tail: Optional[str]
    tail_name: Optional[str]
    notes: Optional[str]
    navigation_only: bool = True


@dataclass(frozen=True)
class UnresolvedRef:
    surface: str
    context: str
    reason: str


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


def to_json_dict(pack: SourcePack) -> dict:
    """Plain-dict view suitable for `json.dumps(..., ensure_ascii=False)`.
    Tuple fields become lists, dataclasses recurse — `asdict` does it
    in one pass."""
    return asdict(pack)


# --- public API ---------------------------------------------------------


def build_source_pack(
    kb: KB,
    claim: str,
    *,
    char_id: Optional[str] = None,
    citation: Optional[str] = None,
    max_stages: int = DEFAULT_MAX_STAGES,
    max_stage_chars: int = DEFAULT_MAX_STAGE_CHARS,
) -> SourcePack:
    """Assemble the evidence bundle for one claim.

    `char_id` anchors the pack to a specific operator (its alters too)
    so the right safe-appearances / handbook / card / relation rows
    land in the bundle. Leave unset for free-form Q&A grounding (the
    pack then carries only what `citation` + literal-overlap surfaces).

    `citation` is the wiki's raw `（出自…）` string (optional). Parsed
    best-effort; whatever resolves becomes a Priority-A candidate
    stage / handbook ref. Whatever doesn't is recorded in `unresolved`.

    Budget knobs: at most `max_stages` chunks in `candidate_stages`,
    each truncated to ≤`max_stage_chars` characters. Handbook sections
    are not budget-capped — they're small by design.
    """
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
}


def _resolve_citation(
    kb: KB,
    citation: Optional[str],
    char_id: Optional[str],
    char_family: tuple[str, ...],
    unresolved: list[UnresolvedRef],
) -> tuple[Optional[ClaimedSourceParse], list[tuple[str, int]], set[str]]:
    """Parse the wiki cite, resolve each hint to a concrete artifact.

    Returns `(claimed_source, citation_stages, citation_handbook_chars)`:

      * `claimed_source` carries every hint with its resolution status.
      * `citation_stages` is a list of `(event_id, stage_idx)` pairs the
        downstream stage selector should prioritize (Priority A).
      * `citation_handbook_chars` is char_ids whose handbook the pack
        should include because the cite pointed at one.
    """
    if not citation:
        return None, [], set()

    hints = cit.parse(citation)
    if not hints:
        return ClaimedSourceParse(raw=citation, hints=()), [], set()

    resolved_hints: list[ResolvedHint] = []
    citation_stages: list[tuple[str, int]] = []
    citation_handbook_chars: set[str] = set()

    for h in hints:
        resolution, reason = _resolve_one_hint(kb, h, char_id, char_family)
        resolved_hints.append(
            ResolvedHint(
                raw=h.raw,
                kind=h.kind,
                kind_surface=h.kind_surface,
                name=h.name,
                sub=h.sub,
                notes=h.notes,
                resolution=resolution,
                unresolved_reason=reason,
            )
        )
        if resolution is None:
            unresolved.append(
                UnresolvedRef(
                    surface=h.raw, context="claimed_source", reason=reason or "unresolved"
                )
            )
            continue
        if "event_id" in resolution and "stage_idx" in resolution:
            citation_stages.append((resolution["event_id"], resolution["stage_idx"]))
        elif "event_id" in resolution:
            ev = kb.event_manifests.get(resolution["event_id"])
            if ev:
                for s in ev["stages"]:
                    citation_stages.append((resolution["event_id"], s["idx"]))
        if "char_id" in resolution:
            citation_handbook_chars.add(resolution["char_id"])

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
        return None, "char_section_no_anchor"

    if h.kind == "module":
        anchor = _pick_handbook_anchor(kb, char_id, char_family, h.name)
        if anchor:
            return {"char_id": anchor, "kind": "module", "module_name": h.name}, None
        return {"kind": "module", "module_name": h.name}, "no_char_anchor"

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
#   - 2-3 char CJK n-grams (the wiki's claim text is mostly CJK)
#   - 4+ char ASCII words (rare names like "Sticker", proper nouns)
# 1-char tokens are too noisy in CJK; 4-grams are sparse and don't add
# much signal. The n-gram set is de-duplicated before scoring so a
# claim line that repeats a phrase doesn't inflate the count.
_CJK_RE = re.compile(r"[㐀-鿿]+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{3,}")


def _claim_tokens(claim: str) -> frozenset[str]:
    tokens: set[str] = set()
    for run in _CJK_RE.findall(claim):
        for n in (2, 3):
            for i in range(len(run) - n + 1):
                tokens.add(run[i : i + n])
    tokens.update(w.lower() for w in _ASCII_WORD_RE.findall(claim))
    return frozenset(tokens)


def _overlap_score(text: str, tokens: frozenset[str]) -> int:
    if not tokens:
        return 0
    lower = text.lower()
    return sum(1 for t in tokens if t in lower)


def _safe_appearance_stages(
    kb: KB, char_id: Optional[str], char_family: tuple[str, ...]
) -> list[tuple[str, int]]:
    """Stages where the char (or any operator-family alter) appears at
    the safe-appearances default — speaker/storyset/summary; narration
    only-by-narration is excluded so we don't pull e.g. 年→今年 stages
    into the pack. Event-scoped summary edges (`stage_idx=None`) are
    expanded to every stage of the event so the literal-overlap
    ranker can still pick the right chapter."""
    out: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    ids = list(char_family) or ([char_id] if char_id else [])
    for cid in ids:
        for a in safe_appearances(kb, cid):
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
    citation_stages: list[tuple[str, int]],
    char_id: Optional[str],
    char_family: tuple[str, ...],
    max_stages: int,
    max_stage_chars: int,
) -> tuple[StageRef, ...]:
    """Two-pass selection:

    Pass 1 (citation_stages, in order)
        — every stage explicitly reached by the wiki cite, regardless
          of literal overlap. The cite is the wiki author's claim about
          source; we surface it even when overlap is zero so the LLM
          can confirm or refute.

    Pass 2 (safe_appearances stages, by overlap)
        — every stage where `char_id` / an alter is at speaker / storyset
          / summary tier; sorted by literal-overlap score (descending).
          Fills the remaining slots up to `max_stages`.

    A stage shows up at most once; `selected_via` carries every reason
    it qualified ("claimed_source" + "safe_appearances" + … ).
    """
    tokens = _claim_tokens(claim)

    selected: dict[tuple[str, int], StageRef] = {}

    for eid, sidx in citation_stages:
        if (eid, sidx) in selected:
            ref = selected[(eid, sidx)]
            selected[(eid, sidx)] = _with_selected_via(ref, "claimed_source")
            continue
        ref = _materialize_stage(
            kb, eid, sidx, tokens, max_stage_chars, ("claimed_source",)
        )
        if ref is not None:
            selected[(eid, sidx)] = ref
        if len(selected) >= max_stages:
            break

    if len(selected) < max_stages:
        pool: list[tuple[int, str, int]] = []
        for eid, sidx in _safe_appearance_stages(kb, char_id, char_family):
            if (eid, sidx) in selected:
                continue
            text = get_stage_text(kb, eid, sidx)
            if text is None:
                continue
            score = _overlap_score(text, tokens)
            pool.append((score, eid, sidx))
        pool.sort(key=lambda r: (-r[0], r[1], r[2]))
        for score, eid, sidx in pool:
            if len(selected) >= max_stages:
                break
            if score == 0 and len(selected) > 0:
                # Don't fill with zero-overlap stages once we already have
                # one — they're navigation noise. (If the citation alone
                # gave us nothing, we'd still want one fallback; the
                # initial-empty guard above covers that.)
                break
            ref = _materialize_stage(
                kb, eid, sidx, tokens, max_stage_chars, ("safe_appearances",)
            )
            if ref is not None:
                selected[(eid, sidx)] = ref

    out = list(selected.values())
    out.sort(key=lambda s: (-s.overlap_score, s.event_id, s.stage_idx))
    return tuple(out)


def _with_selected_via(ref: StageRef, extra: str) -> StageRef:
    if extra in ref.selected_via:
        return ref
    return StageRef(
        event_id=ref.event_id,
        event_name=ref.event_name,
        stage_idx=ref.stage_idx,
        stage_name=ref.stage_name,
        avg_tag=ref.avg_tag,
        text=ref.text,
        line_count=ref.line_count,
        char_count=ref.char_count,
        truncated=ref.truncated,
        selected_via=ref.selected_via + (extra,),
        overlap_score=ref.overlap_score,
    )


def _materialize_stage(
    kb: KB,
    event_id: str,
    stage_idx: int,
    tokens: frozenset[str],
    max_stage_chars: int,
    selected_via: tuple[str, ...],
) -> Optional[StageRef]:
    """Read the stage chunk; truncate to `max_stage_chars` chars; score.
    Returns `None` if the chunk is missing (a stale manifest entry —
    the auditor should re-build the KB)."""
    text = get_stage_text(kb, event_id, stage_idx)
    if text is None:
        return None
    full_len = len(text)
    truncated = False
    if full_len > max_stage_chars:
        text = text[:max_stage_chars]
        truncated = True
    score = _overlap_score(text, tokens)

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
        line_count=text.count("\n") + (0 if text.endswith("\n") or text == "" else 1),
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
        for sec in paths.HANDBOOK_SECTIONS:
            p = paths.char_section_path(kb.root, cid, sec)
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8")
            if not text.strip():
                continue
            out.append(
                HandbookSection(
                    char_id=cid,
                    char_name=name,
                    section=sec,
                    text=text,
                    line_count=text.count("\n") + (0 if text.endswith("\n") or text == "" else 1),
                    char_count=len(text),
                )
            )
    return tuple(out)


def _collect_relation_hints(kb: KB, char_id: Optional[str]) -> tuple[RelationHint, ...]:
    """Typed-relation rows touching the char's entity id. The relations
    layer keys on entity_id (≡ char_id for operators), so a direct
    `relations_for_entity` call suffices. Marked `navigation_only=True`
    because the current bake has no quote/evidence field — the LLM
    auditor must not cite a relation row as its grounding evidence."""
    if not char_id:
        return ()
    rows = relations_for_entity(kb, char_id)
    out: list[RelationHint] = []
    for r in rows:
        out.append(
            RelationHint(
                head=r.get("head"),
                type=r.get("type"),
                tail=r.get("tail"),
                tail_name=r.get("tail_name"),
                notes=r.get("notes"),
            )
        )
    return tuple(out)

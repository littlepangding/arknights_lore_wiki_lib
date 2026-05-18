"""Deterministic QA report over baked event summaries.

Surfaces four kinds of suspicious patterns in the `<关键人物>` blocks of
`kb/summaries/events/*.md`:

1. **Unresolved names** — surface tokens that no alias index (operator,
   curated entity, extended_char NPC, auto-seed) maps to any id.
   Includes names dropped by the build's ``--min-event-count`` floor;
   the QA report is the only place a curator can see what was filtered.
2. **Tier-D singletons** — entities of ``entity_type="unknown"`` that
   appear in exactly one event. They survived the floor (or the floor
   was lowered) but a one-event mention is still suspicious as a
   wiki-summary artifact.
3. **Role-phrase patterns** — surface names matching role-phrase /
   sentence-noise regexes (``…干员``, ``博士.``, trailing-period names,
   etc.). The summarizer occasionally puts a role description or a
   sentence fragment in `<关键人物>` instead of a real name.
4. **Summary-without-participant** — operator (resolved through an
   alias) listed in `<关键人物>` for an event with zero matching
   participant-edge rows. The summary asserts the operator was present;
   the raw script doesn't speak / mention them. Likely an LLM
   misattribution.

No LLM. Reads only the baked summaries + the loaded KB. Output is a
list of typed records (rendered to markdown by the CLI) plus counts.
The module is testable against a synthetic summary corpus — no game
data required.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from libs.kb.participants import parse_key_chars
from libs.kb.query import list_entities

if TYPE_CHECKING:
    from libs.kb.query import KB


# --- record types -----------------------------------------------------


@dataclass(frozen=True)
class UnresolvedName:
    """A `<关键人物>` surface that no alias index maps. ``event_ids`` is
    capped at 5 — full count in ``total_events``."""

    name: str
    event_ids: list[str]
    total_events: int


@dataclass(frozen=True)
class SingletonEntity:
    """Tier-D (``entity_type='unknown'``) entity with exactly one event
    in the summary-source appearance index. Likely a wiki artifact but
    the floor would normally hide it."""

    entity_id: str
    name: str
    event_id: str


@dataclass(frozen=True)
class RolePhraseSurface:
    """A `<关键人物>` surface matching a role-phrase / sentence-noise
    regex. ``pattern`` names which regex matched so a curator can decide
    whether the regex itself needs tuning."""

    name: str
    pattern: str
    event_ids: list[str]
    total_events: int


@dataclass(frozen=True)
class SummaryWithoutParticipant:
    """A resolved operator listed in an event's `<关键人物>` whose
    participant-edge index has no row for that event. The raw script
    doesn't actually feature them."""

    char_id: str
    char_name: str
    event_id: str
    matched_surface: str


@dataclass(frozen=True)
class QAReport:
    unresolved: list[UnresolvedName] = field(default_factory=list)
    singletons: list[SingletonEntity] = field(default_factory=list)
    role_phrases: list[RolePhraseSurface] = field(default_factory=list)
    summary_without_participant: list[SummaryWithoutParticipant] = field(
        default_factory=list
    )

    def total_findings(self) -> int:
        return (
            len(self.unresolved)
            + len(self.singletons)
            + len(self.role_phrases)
            + len(self.summary_without_participant)
        )


# --- role-phrase patterns ---------------------------------------------


# Pattern labels surface in the report (and JSON output) so a curator
# can see why a name was flagged. Exposed as module-level constants so
# tests and tooling reference the name, not the spelled-out string —
# renaming a label is then a single-site change.
PATTERN_TRAILING_PERIOD = "trailing_period"
PATTERN_TRAILING_COMMA = "trailing_comma"
PATTERN_OPERATOR_ROLE = "operator_role"
PATTERN_DOCTOR_QUALIFIER = "doctor_qualifier"
PATTERN_POSSESSIVE_DESCRIPTOR = "possessive_descriptor"

# A small, conservative set. New patterns should err on the side of
# false-negatives — over-flagging real names is the worse failure mode
# (the report becomes noise and a curator stops reading).
_ROLE_PHRASE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Trailing punctuation — almost always a sentence fragment, not a name.
    (PATTERN_TRAILING_PERIOD, re.compile(r".+。$")),
    (PATTERN_TRAILING_COMMA, re.compile(r".+[,，]$")),
    # Role-phrase: `XX干员`, `XX医生`, `XX博士`, etc. The summarizer
    # sometimes uses the role instead of the named character. Only the
    # role-suffix forms are matched; the bare role nouns (`干员`, `博士`)
    # would over-match real entities (`博士` resolves to the protagonist).
    (PATTERN_OPERATOR_ROLE, re.compile(r".{2,}干员$")),
    (PATTERN_DOCTOR_QUALIFIER, re.compile(r".{1,}博士的.+")),
    # `XX的XX` possessive descriptors used as a stand-in for a name:
    # `年的父亲`, `罗德岛的领袖`, etc.
    (PATTERN_POSSESSIVE_DESCRIPTOR, re.compile(r".{1,}的.{1,}$")),
)


def _detect_pattern(name: str) -> str | None:
    """Return the first matching pattern label, or None."""
    for label, pat in _ROLE_PHRASE_PATTERNS:
        if pat.fullmatch(name):
            return label
    return None


# --- summary walker ---------------------------------------------------


def walk_key_chars(summaries_root: Path) -> dict[str, list[str]]:
    """Return ``name -> sorted list of event_ids`` from every event
    summary's `<关键人物>` tag. Stage summaries are not walked — they
    repeat the event-level names and a name appearing in multiple
    stages of the same event is still one event-level signal.

    A missing or empty `summaries_root/events/` directory yields an
    empty mapping; callers don't have to pre-check.
    """
    out: dict[str, set[str]] = defaultdict(set)
    events_dir = summaries_root / "events"
    if not events_dir.is_dir():
        return {}
    for p in sorted(events_dir.glob("*.md")):
        event_id = p.stem
        try:
            names = parse_key_chars(p.read_text(encoding="utf-8"))
        except OSError:
            continue
        for n in names:
            out[n].add(event_id)
    return {n: sorted(evs) for n, evs in out.items()}


# --- pass implementations ---------------------------------------------


def _resolve_to_anything(
    name: str,
    *,
    alias_to_char_ids: dict[str, list[str]],
    entity_alias_to_ids: dict[str, list[str]],
) -> bool:
    """A name is "resolvable" iff some alias index maps it to at least
    one id — operator (`alias_to_char_ids`) or entity
    (`entity_alias_to_ids`). Either one is enough; ambiguous matches
    still count as resolved (the curator can address ambiguity
    separately)."""
    return bool(alias_to_char_ids.get(name)) or bool(entity_alias_to_ids.get(name))


def _capped(evs: list[str], max_event_ids: int) -> tuple[list[str], int]:
    """Common cap-and-truncate used by name-keyed findings: return
    ``(sample, total)`` where `sample` is the first N event_ids and
    `total` is the full count."""
    return list(evs[:max_event_ids]), len(evs)


def detect_unresolved(
    name_events: dict[str, list[str]],
    *,
    alias_to_char_ids: dict[str, list[str]],
    entity_alias_to_ids: dict[str, list[str]],
    max_event_ids: int = 5,
) -> list[UnresolvedName]:
    """Names from `walk_key_chars` that no alias index resolves. Sort
    by ``(-total_events, name)`` so the most-frequent unresolved names
    surface first — those are the most-valuable curation targets."""
    out: list[UnresolvedName] = []
    for name, evs in name_events.items():
        if _resolve_to_anything(
            name,
            alias_to_char_ids=alias_to_char_ids,
            entity_alias_to_ids=entity_alias_to_ids,
        ):
            continue
        sample, total = _capped(evs, max_event_ids)
        out.append(UnresolvedName(name=name, event_ids=sample, total_events=total))
    out.sort(key=lambda r: (-r.total_events, r.name))
    return out


def detect_singletons(kb: "KB") -> list[SingletonEntity]:
    """Tier-D entities (``entity_type='unknown'``) whose appearance
    index has exactly one distinct ``event_id``. A name that survives
    the build floor but only ever appears in one event is still
    suspicious as a wiki artifact."""
    out: list[SingletonEntity] = []
    for e in list_entities(kb, "unknown"):
        rows = kb.entity_to_events_summary.get(e["id"], [])
        distinct_events = {r["event_id"] for r in rows}
        if len(distinct_events) == 1:
            out.append(
                SingletonEntity(
                    entity_id=e["id"],
                    name=e["name"],
                    event_id=next(iter(distinct_events)),
                )
            )
    out.sort(key=lambda r: r.name)
    return out


def detect_role_phrases(
    name_events: dict[str, list[str]], *, max_event_ids: int = 5,
) -> list[RolePhraseSurface]:
    """Names matching one of :data:`_ROLE_PHRASE_PATTERNS`. Sort by
    ``(-total_events, name)``."""
    out: list[RolePhraseSurface] = []
    for name, evs in name_events.items():
        label = _detect_pattern(name)
        if label is None:
            continue
        sample, total = _capped(evs, max_event_ids)
        out.append(
            RolePhraseSurface(
                name=name, pattern=label, event_ids=sample, total_events=total,
            )
        )
    out.sort(key=lambda r: (-r.total_events, r.name))
    return out


def detect_summary_without_participant(kb: "KB") -> list[SummaryWithoutParticipant]:
    """For each ``(char_id, event_id)`` in ``char_to_events_summary``,
    flag the event when ``char_to_events_participant`` has no matching
    row for the same event. Only operators (rows in
    ``char_to_events_summary``) are checked — non-operators have no
    participant edge layer by design and would always trigger here."""
    out: list[SummaryWithoutParticipant] = []
    for char_id, summary_rows in kb.char_to_events_summary.items():
        participant_rows = kb.char_to_events_participant.get(char_id, [])
        participant_events = {r["event_id"] for r in participant_rows}
        meta = kb.char_manifests.get(char_id) or {}
        char_name = meta.get("name") or char_id
        # Walk distinct events in the summary index; one row per
        # `(char_id, event_id)` even when several stages claim them.
        seen_events: set[str] = set()
        for row in summary_rows:
            event_id = row["event_id"]
            if event_id in seen_events:
                continue
            seen_events.add(event_id)
            if event_id in participant_events:
                continue
            matched = (row.get("matched_aliases") or [""])[0]
            out.append(
                SummaryWithoutParticipant(
                    char_id=char_id,
                    char_name=char_name,
                    event_id=event_id,
                    matched_surface=matched,
                )
            )
    out.sort(key=lambda r: (r.event_id, r.char_id))
    return out


# --- top-level driver -------------------------------------------------


def build_qa_report(kb: "KB") -> QAReport:
    """Run all four passes against the loaded KB. The summary walk is
    keyed off ``kb.summaries_root``; an unset summaries_root yields no
    unresolved / role-phrase findings (the singletons and
    summary-without-participant passes still run because they don't
    need the raw summary text)."""
    name_events: dict[str, list[str]] = {}
    if kb.summaries_root is not None:
        name_events = walk_key_chars(kb.summaries_root)
    return QAReport(
        unresolved=detect_unresolved(
            name_events,
            alias_to_char_ids=kb.alias_to_char_ids,
            entity_alias_to_ids=kb.entity_alias_to_ids,
        ),
        singletons=detect_singletons(kb),
        role_phrases=detect_role_phrases(name_events),
        summary_without_participant=detect_summary_without_participant(kb),
    )


# --- markdown rendering -----------------------------------------------


def render_report(report: QAReport) -> str:
    """Render a QAReport to a markdown string. Each section is omitted
    when empty so a clean KB produces a short report. Sample event_ids
    are truncated where the record type already capped them."""
    parts: list[str] = []
    parts.append(f"# Summary QA Report\n")
    parts.append(
        f"Total findings: **{report.total_findings()}**  \n"
        f"- Unresolved `<关键人物>` names: {len(report.unresolved)}\n"
        f"- Tier-D singletons: {len(report.singletons)}\n"
        f"- Role-phrase patterns: {len(report.role_phrases)}\n"
        f"- Summary-without-participant: {len(report.summary_without_participant)}\n"
    )

    if report.unresolved:
        parts.append("\n## Unresolved `<关键人物>` names\n")
        parts.append(
            "Surface names that no alias index maps. Most-frequent first — "
            "those are the highest-value curation candidates.\n\n"
        )
        parts.append("| name | events | sample event_ids |\n")
        parts.append("|---|---|---|\n")
        for r in report.unresolved:
            sample = ", ".join(r.event_ids)
            more = (
                f" (+{r.total_events - len(r.event_ids)})"
                if r.total_events > len(r.event_ids)
                else ""
            )
            parts.append(f"| `{r.name}` | {r.total_events} | {sample}{more} |\n")

    if report.singletons:
        parts.append("\n## Tier-D singletons\n")
        parts.append(
            "Auto-seeded entities (`entity_type='unknown'`) whose summary "
            "appearance index lists exactly one event. They survived the "
            "build floor; a curator may want to inspect or promote.\n\n"
        )
        parts.append("| name | entity_id | event_id |\n")
        parts.append("|---|---|---|\n")
        for r in report.singletons:
            parts.append(f"| `{r.name}` | `{r.entity_id}` | {r.event_id} |\n")

    if report.role_phrases:
        parts.append("\n## Role-phrase / sentence-noise patterns\n")
        parts.append(
            "Names matching a role-phrase or sentence-fragment regex. "
            "The summarizer occasionally emits role descriptions instead "
            "of a real name; these are the worst offenders.\n\n"
        )
        parts.append("| name | pattern | events | sample event_ids |\n")
        parts.append("|---|---|---|---|\n")
        for r in report.role_phrases:
            sample = ", ".join(r.event_ids)
            more = (
                f" (+{r.total_events - len(r.event_ids)})"
                if r.total_events > len(r.event_ids)
                else ""
            )
            parts.append(
                f"| `{r.name}` | `{r.pattern}` | {r.total_events} | {sample}{more} |\n"
            )

    if report.summary_without_participant:
        parts.append("\n## Summary asserts operator, raw script doesn't\n")
        parts.append(
            "Operator listed in an event's `<关键人物>` block but absent "
            "from the participant-edge layer for that event. The summary "
            "claims they were present; the raw script doesn't speak or "
            "mention them. Likely an LLM misattribution.\n\n"
        )
        parts.append("| char | event | matched surface |\n")
        parts.append("|---|---|---|\n")
        for r in report.summary_without_participant:
            parts.append(
                f"| `{r.char_name}` ({r.char_id}) | {r.event_id} "
                f"| `{r.matched_surface}` |\n"
            )

    if report.total_findings() == 0:
        parts.append("\n_(no findings — the summary corpus is clean)_\n")
    return "".join(parts)

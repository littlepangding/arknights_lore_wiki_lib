"""Cross-page consistency probe — adversarial question generator (no LLM).

`kb_audit_wiki` audits a single wiki page against its own sources. It
cannot see the failure mode where two pages disagree about a shared
entity (shu vs nian on Sui rank/family) or one page over-identifies an
unnamed hint slot from the relation graph (the TC-1 黍/弟弟 vector).
This probe seeds those cross-page questions deterministically; an LLM
follow-up (via `source_pack` + `audit_claim`) is optional and gated.

Three seeds, all code, no LLM:

* ``shared_named_entity_drift`` — every name appearing in ``<相关角色>``
  on ≥2 ``char_v3/<file>.txt`` pages. Each bullet is surfaced verbatim
  so a reviewer can spot semantic drift the code cannot.
* ``hinted_relation_over_id`` — relation rows with ``tail=null``
  (genuine ``name:null`` hints OR bake-ambiguous candidates). A char
  page that commits to a single name for the head's role is a
  candidate over-identification.
* ``sibling_card_conflict`` — ``family_of`` edges between two operator
  entities whose deterministic cards disagree on ``nationId`` or
  ``basic_info`` (``种族`` / ``出身地`` / ``生日``).

Output: ``list[ProbeQuestion]`` with structured evidence + a
``suggested_source_pack`` dict (claim / char_id / citation) the agent
can hand to ``kb_source_pack`` for LLM follow-up.

This module is pure code, read-only against the KB. The wiki-walk
half takes a ``{path: text}`` dict from the caller — tests synthesise
those in-memory without touching the live wiki.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal, Optional

from libs.bases import extract_tagged_contents
from libs.kb.audit_wiki import _BULLET_ITEM_RE, _NUMBERED_ITEM_RE
from libs.kb.query import KB, get_card


Seed = Literal[
    "shared_named_entity_drift",
    "hinted_relation_over_id",
    "sibling_card_conflict",
]
# The canonical seed list — drives argparse choices, ProbeReport iteration,
# and summarize_report. Single source of truth so adding a seed touches
# only the implementation + this tuple.
SEEDS: tuple[Seed, ...] = (
    "shared_named_entity_drift",
    "hinted_relation_over_id",
    "sibling_card_conflict",
)
Severity = Literal["error", "warn", "info"]


@dataclass(frozen=True)
class ProbeQuestion:
    """One adversarial question. ``evidence`` is the structured payload
    the renderer / CLI prints verbatim; ``suggested_source_pack`` is the
    claim+context an agent can pipe into ``kb_source_pack`` for the
    optional LLM verdict. ``pages`` is the set of ``char_v3/<file>.txt``
    paths (or relation row identifiers) implicated."""

    seed: Seed
    code: str
    severity: Severity
    message: str
    pages: list[str]
    evidence: dict
    suggested_source_pack: dict


# --- wiki parsing helpers -------------------------------------------

# `<相关角色>` bullets are one per line: "name：description" with either
# the Chinese full-width colon or the ASCII one. We split on the first
# colon found.
_COLON_SPLIT_RE = re.compile(r"[:：]")


def _parse_related_chars_block(text: str) -> list[tuple[str, str]]:
    """Pull bullets out of the wiki's ``<相关角色>`` block. Returns
    ``[(name, description)]`` with leading list markers (``-``, ``*``,
    ``1.``, ``1、``, ``一、``) stripped and surrounding whitespace
    trimmed. Lines without a colon are dropped — the schema requires
    ``name：description``. Reuses audit_wiki's bullet/numbered regexes
    so a new marker style added there is picked up here automatically."""
    bodies = extract_tagged_contents(text, "相关角色")
    if not bodies:
        return []
    out: list[tuple[str, str]] = []
    for raw in bodies[0].splitlines():
        line = _NUMBERED_ITEM_RE.sub("", _BULLET_ITEM_RE.sub("", raw.strip()))
        if not line:
            continue
        m = _COLON_SPLIT_RE.search(line)
        if not m:
            continue
        name = line[: m.start()].strip()
        desc = line[m.end():].strip()
        if name:
            out.append((name, desc))
    return out


def _page_char_id(text: str) -> Optional[str]:
    """The ``<ID>`` tag value from a char_v3 page, or ``None`` if the
    page is missing one — the consistency probe still keys probes by
    file path in that case."""
    ids = extract_tagged_contents(text, "ID")
    if ids:
        v = ids[0].strip()
        if v:
            return v
    return None


def collect_related_chars(pages: dict[str, str]) -> dict[str, list[dict]]:
    """Walk every page and build ``{name: [{page, char_id, description}]}``.

    Public so a CLI can dump it independently — the same map seeds
    ``find_shared_named_entities`` and any future seed that wants to
    diff bullets across pages."""
    by_name: dict[str, list[dict]] = defaultdict(list)
    for path, text in pages.items():
        cid = _page_char_id(text)
        for name, desc in _parse_related_chars_block(text):
            by_name[name].append(
                {"page": path, "char_id": cid, "description": desc}
            )
    return dict(by_name)


# --- seed 1: shared named entity drift ------------------------------


# Default ceiling on how many pages a single name may appear on
# before the probe drops it as a universal-reference. Across the live
# 1728-page corpus, names like `博士` / `凯尔希` / `阿米娅` show up on
# 80-218 pages each — comparing those produces a useless wall of
# bullets and burns LLM budget on prompts no human will read. Eight
# pages still catches the shu-vs-nian shape (Sui family is ~8 named
# operators) without admitting the universal-handler noise.
DEFAULT_MAX_PAGES_PER_NAME = 8


def find_shared_named_entities(
    pages: dict[str, str],
    *,
    min_pages: int = 2,
    max_pages_per_name: Optional[int] = DEFAULT_MAX_PAGES_PER_NAME,
    head_pages: Optional[Iterable[str]] = None,
) -> list[ProbeQuestion]:
    """A name appearing in ``<相关角色>`` on ≥``min_pages`` distinct
    char_v3 pages is a cross-page consistency candidate. The probe
    surfaces every bullet verbatim; the LLM follow-up judges whether
    the descriptions agree (shu vs nian on Sui rank/family is the
    canonical regression — see ``docs/proposals/lore-accuracy-plan.md``
    TC-1 / TC-2).

    Two filters control the signal-to-noise ratio:

    * ``max_pages_per_name`` drops names mentioned on more pages than
      the cap (universal characters; see :data:`DEFAULT_MAX_PAGES_PER_NAME`).
      Set ``None`` to disable.
    * ``head_pages`` scopes the probe to names mentioned on at least
      one of those pages. The audit-wiki-page skill passes the page
      under audit so the probe surfaces only that head's neighbourhood
      — without it, a full-corpus run emits 900+ findings.
    """
    by_name = collect_related_chars(pages)
    head_set = set(head_pages) if head_pages is not None else None
    findings: list[ProbeQuestion] = []
    for name in sorted(by_name):
        rows = by_name[name]
        # Two bullets on the *same* page (an alter situation) shouldn't
        # count as cross-page; key by page path.
        distinct_pages = {r["page"] for r in rows}
        if len(distinct_pages) < min_pages:
            continue
        if max_pages_per_name is not None and len(distinct_pages) > max_pages_per_name:
            continue
        if head_set is not None and not (distinct_pages & head_set):
            continue
        bullets = [
            {"page": r["page"], "char_id": r["char_id"], "description": r["description"]}
            for r in rows
        ]
        head_names = sorted(
            {Path(r["page"]).stem for r in rows}
        )
        findings.append(ProbeQuestion(
            seed="shared_named_entity_drift",
            code="multi_page_reference",
            severity="info",
            message=(
                f"`{name}` is described in <相关角色> on {len(distinct_pages)} "
                f"char_v3 pages ({', '.join(head_names)}) — do the descriptions agree?"
            ),
            pages=sorted(distinct_pages),
            evidence={"name": name, "bullets": bullets},
            suggested_source_pack={
                "claim": (
                    f"以下几页对“{name}”的描述是否相互一致？\n"
                    + "\n".join(
                        f"- {Path(b['page']).stem}: {b['description']}"
                        for b in bullets
                    )
                ),
                "char_id": None,
                "citation": None,
            },
        ))
    return findings


# --- seed 2: hinted relation over-identification --------------------

# Heuristics that a `notes` field describes a *genuinely unnamed* hint
# slot ("名" / "口中 …" / "无名" etc.). The bake itself doesn't produce
# these today (its `tail=null` rows are always ambiguous candidates) —
# the heuristic catches future curated hints + flags ambiguous bake
# rows for cross-page review.
_HINT_NOTE_MARKERS: tuple[str, ...] = (
    "未具名", "未具", "未名", "无名", "未透露", "不具名",
    "口中", "提及", "提到", "未明示",
)


def _is_hint_row(row: dict) -> bool:
    """``tail=null`` AND either curated-hint shape (``tail_name`` empty
    + notes mentioning unnamed-ness) OR bake-ambiguous (``tail_name``
    set + ``ambiguous_candidates``). Both shapes are over-identification
    risks the probe surfaces."""
    if row.get("tail") is not None:
        return False
    if row.get("ambiguous_candidates"):
        return True
    notes = row.get("notes") or ""
    if not row.get("tail_name") and any(m in notes for m in _HINT_NOTE_MARKERS):
        return True
    return False


def find_hinted_relation_over_id(
    pages: dict[str, str],
    kb: KB,
    *,
    head_char_ids: Optional[Iterable[str]] = None,
) -> list[ProbeQuestion]:
    """For every relation row whose ``tail`` is null (curated hint or
    bake-ambiguous), check whether some char_v3 page's ``<相关角色>``
    block commits to a *specific* name for the head's role. The match
    is intentionally loose — page bullets are ``name：description`` and
    we cross-reference against the head's char_v3 page, surfacing the
    bullet text so a reviewer (or LLM) can judge whether the page is
    over-identifying the hint.

    The hint slot itself is the probe target. The head's page bullets
    that *describe a relation* (i.e. any bullet whose description hints
    at the same role-type — sibling/弟弟/姐姐/etc.) are attached as
    candidates. Code can't disambiguate roles reliably, so every bullet
    on the head's page is surfaced and the LLM follow-up filters.

    ``head_char_ids`` scopes the walk to relation rows whose ``head``
    matches one of the given char_ids — the audit-wiki-page skill
    passes the page under audit so seed 2 surfaces only that head's
    hint slots (without it, the full corpus emits every ambiguous-tail
    bake row)."""
    head_filter = set(head_char_ids) if head_char_ids is not None else None
    by_name = collect_related_chars(pages)
    # Build a head→bullets index so we don't re-walk pages per row.
    head_to_bullets: dict[str, list[dict]] = defaultdict(list)
    for name, rows in by_name.items():
        for r in rows:
            head_to_bullets[r["page"]].append(
                {"name": name, **r}
            )

    # Map head_char_id → list of (page_path, bullets).
    by_head_char: dict[str, list[tuple[str, list[dict]]]] = defaultdict(list)
    for page, text in pages.items():
        cid = _page_char_id(text)
        if not cid:
            continue
        by_head_char[cid].append((page, head_to_bullets.get(page, [])))

    findings: list[ProbeQuestion] = []
    for row in kb.relations:
        if not _is_hint_row(row):
            continue
        head = row["head"]
        if head_filter is not None and head not in head_filter:
            continue
        head_pages = by_head_char.get(head, [])
        # `bullets_seen` only counts a single page's bullets once even
        # if the head has alters with their own pages — keeps the probe
        # focused on the assertion under review.
        all_bullets: list[dict] = []
        page_paths: list[str] = []
        for page, bullets in head_pages:
            if bullets:
                page_paths.append(page)
                all_bullets.extend(bullets)
        # Even if no head page lists candidate bullets, surface the row
        # so the agent sees the hint exists. `pages` carries the row
        # locator as a synthetic id (no file path).
        locator = f"relations.jsonl#{row['head']}/{row['type']}/{row.get('tail_name') or 'null'}"
        evidence_row = {
            "head": head,
            "type": row["type"],
            "tail_name": row.get("tail_name"),
            "ambiguous_candidates": row.get("ambiguous_candidates", []),
            "notes": row.get("notes", ""),
            "source": row.get("source", ""),
        }
        findings.append(ProbeQuestion(
            seed="hinted_relation_over_id",
            code="hint_or_ambiguous",
            severity="info",
            message=(
                f"relation `{head} -[{row['type']}]-> ?` is hinted/ambiguous "
                f"(tail_name={row.get('tail_name')!r}, "
                f"ambiguous_candidates={row.get('ambiguous_candidates') or []}); "
                f"is it over-identified by any char_v3 page?"
            ),
            pages=page_paths or [locator],
            evidence={"row": evidence_row, "head_page_bullets": all_bullets},
            suggested_source_pack={
                "claim": (
                    f"关系表中 `{head}` 有一条 `{row['type']}` 的关系，"
                    f"对端 tail 为空（notes='{row.get('notes', '')}'，"
                    f"tail_name={row.get('tail_name')!r}）。"
                    f"是否有其他页面把它具体识别为某位已知角色？"
                ),
                "char_id": head,
                "citation": None,
            },
        ))
    return findings


# --- seed 3: sibling card conflict ----------------------------------


# `basic_info` fields the probe diffs across family-related entities.
# Order matters for the report — `nationId` is on the row itself so
# we keep it leading; the rest come from `basic_info`. Adding a field
# here automatically extends the diff.
SIBLING_DIFF_FIELDS: tuple[str, ...] = ("nationId", "种族", "出身地", "生日")

# Notes substrings that identify a `family_of` edge as a sibling-shape
# relation, narrowing seed 3 to where card disagreements are actually
# anomalous. A `family_of` row whose notes are "舅舅"/"养母"/"远亲" is
# expected to span nations + races and would only add noise to the
# probe. Live bake (1693 edges) carries ~169 `family_of` rows; this
# filter prunes the ~half that are parent/uncle/foster/etc.
_SIBLING_NOTE_MARKERS: tuple[str, ...] = (
    "兄", "姐", "弟", "妹", "胞", "孪生", "双胞胎",
)


def _card_value(card: dict, field_name: str) -> Optional[str]:
    """Read a diff field. ``nationId`` sits at the card root; everything
    else is inside ``basic_info``. Empty string normalised to ``None`` so
    we don't false-positive on a blank-vs-set comparison."""
    if field_name == "nationId":
        v = card.get("nationId")
    else:
        v = (card.get("basic_info") or {}).get(field_name)
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _is_sibling_edge(row: dict) -> bool:
    """``family_of`` rows whose notes contain a sibling marker. A row
    with empty notes falls back to True — the LLM emitted ``family_of``
    without qualifier, so treat as candidate sibling rather than skip
    silently (the user can dismiss in review)."""
    if row.get("type") != "family_of":
        return False
    notes = row.get("notes") or ""
    if not notes.strip():
        return True
    return any(m in notes for m in _SIBLING_NOTE_MARKERS)


def find_sibling_card_conflicts(
    kb: KB,
    *,
    head_char_ids: Optional[Iterable[str]] = None,
) -> list[ProbeQuestion]:
    """For every sibling-shape ``family_of`` edge between two operator
    entities, diff their deterministic cards on ``SIBLING_DIFF_FIELDS``.
    Conflicts (two non-null values that disagree) are flagged. A pair
    shows up at most once per field — direction-insensitive. Non-sibling
    family edges (uncle/养子/远亲/...) are skipped via the notes
    heuristic; see :func:`_is_sibling_edge`.

    ``head_char_ids`` keeps only pairs where at least one side is in
    the filter — the audit-wiki-page skill scopes seed 3 to the head's
    family neighbourhood. Without it the live corpus emits dozens of
    conflicts irrelevant to any single audit."""
    head_filter = set(head_char_ids) if head_char_ids is not None else None
    findings: list[ProbeQuestion] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    for row in kb.relations:
        if not _is_sibling_edge(row):
            continue
        head, tail = row.get("head"), row.get("tail")
        if not (isinstance(head, str) and isinstance(tail, str)):
            continue
        if not (head.startswith("char_") and tail.startswith("char_")):
            continue
        if head_filter is not None and head not in head_filter and tail not in head_filter:
            continue
        a, b = sorted([head, tail])
        head_card = get_card(kb, head)
        tail_card = get_card(kb, tail)
        if head_card is None or tail_card is None:
            continue
        # Pre-bind the sorted-side cards so the evidence dict doesn't
        # re-fetch via `get_card`. `get_card` reads from disk every
        # call; with up to ~340 conflicts on the live corpus this
        # saved ~340 redundant JSON reads per probe run.
        a_card, b_card = (head_card, tail_card) if a == head else (tail_card, head_card)
        for field_name in SIBLING_DIFF_FIELDS:
            va = _card_value(head_card, field_name)
            vb = _card_value(tail_card, field_name)
            if va is None or vb is None:
                continue
            if va == vb:
                continue
            key = (a, b, field_name)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            findings.append(ProbeQuestion(
                seed="sibling_card_conflict",
                code="family_card_disagrees",
                severity="warn",
                message=(
                    f"family_of edge `{head} ↔ {tail}` — cards disagree on "
                    f"`{field_name}` ({va!r} vs {vb!r})"
                ),
                pages=[f"card:{a}", f"card:{b}"],
                evidence={
                    "field": field_name,
                    "left": {"char_id": a, "value": _card_value(a_card, field_name)},
                    "right": {"char_id": b, "value": _card_value(b_card, field_name)},
                    "relation_notes": row.get("notes", ""),
                },
                suggested_source_pack={
                    "claim": (
                        f"卡片记录 `{a}.{field_name}={va}` 与 "
                        f"`{b}.{field_name}={vb}` 是否真的对应同一个家族关系？"
                    ),
                    "char_id": a,
                    "citation": None,
                },
            ))
    return findings


# --- top-level + IO -------------------------------------------------


def load_char_v3_pages(
    char_v3_root: Path,
    *,
    only: Optional[Iterable[str]] = None,
) -> dict[str, str]:
    """Read every ``char_v3/<file>.txt``. ``only`` restricts to a set of
    file stems (e.g. ``{'char_010_chen', 'char_2025_shu'}``) — useful
    for scoping a probe to one operator's neighbourhood."""
    out: dict[str, str] = {}
    if not char_v3_root.is_dir():
        return out
    only_set = set(only) if only is not None else None
    for p in sorted(char_v3_root.glob("*.txt")):
        if only_set is not None and p.stem not in only_set:
            continue
        out[str(p)] = p.read_text(encoding="utf-8")
    return out


@dataclass(frozen=True)
class ProbeReport:
    """Aggregated probe output — one entry per seed plus a flat ``all``
    convenience view. The CLI prints seeds in ``SEEDS`` order.

    ``by_seed`` is the canonical storage; the per-seed attribute
    properties exist for backwards compatibility with callers that
    indexed individual fields. Adding a seed: extend ``SEEDS`` + add
    the bucket to ``by_seed`` at construction — nothing else changes."""

    by_seed: dict[Seed, list[ProbeQuestion]] = field(default_factory=dict)

    @property
    def all(self) -> list[ProbeQuestion]:
        out: list[ProbeQuestion] = []
        for s in SEEDS:
            out.extend(self.by_seed.get(s, []))
        return out

    @property
    def shared_named_entity_drift(self) -> list[ProbeQuestion]:
        return list(self.by_seed.get("shared_named_entity_drift", []))

    @property
    def hinted_relation_over_id(self) -> list[ProbeQuestion]:
        return list(self.by_seed.get("hinted_relation_over_id", []))

    @property
    def sibling_card_conflict(self) -> list[ProbeQuestion]:
        return list(self.by_seed.get("sibling_card_conflict", []))


def run_consistency_probe(
    pages: dict[str, str],
    kb: KB,
    *,
    seeds: Optional[Iterable[Seed]] = None,
    head_pages: Optional[Iterable[str]] = None,
    head_char_ids: Optional[Iterable[str]] = None,
    max_pages_per_name: Optional[int] = DEFAULT_MAX_PAGES_PER_NAME,
) -> ProbeReport:
    """Run every seed against the given ``{path: text}`` page dict + KB.
    ``seeds`` restricts which seeds to run; ``None`` runs all three.
    ``head_pages`` (seed 1) and ``head_char_ids`` (seeds 2, 3) scope
    the probes to a single head's neighbourhood — the audit-wiki-page
    skill passes both, so a full-corpus walk is reduced to the
    findings actually relevant to the page under audit.
    ``max_pages_per_name`` is forwarded to seed 1."""
    seeds_set = set(seeds) if seeds is not None else set(SEEDS)
    by_seed: dict[Seed, list[ProbeQuestion]] = {s: [] for s in SEEDS}
    if "shared_named_entity_drift" in seeds_set:
        by_seed["shared_named_entity_drift"] = find_shared_named_entities(
            pages,
            head_pages=head_pages,
            max_pages_per_name=max_pages_per_name,
        )
    if "hinted_relation_over_id" in seeds_set:
        by_seed["hinted_relation_over_id"] = find_hinted_relation_over_id(
            pages, kb, head_char_ids=head_char_ids,
        )
    if "sibling_card_conflict" in seeds_set:
        by_seed["sibling_card_conflict"] = find_sibling_card_conflicts(
            kb, head_char_ids=head_char_ids,
        )
    return ProbeReport(by_seed=by_seed)


def summarize_report(report: ProbeReport) -> dict[str, int]:
    """One-line counters per seed for the CLI header and the
    ``audit-wiki-page`` skill's gate summary."""
    out: dict[str, int] = {s: len(report.by_seed.get(s, [])) for s in SEEDS}
    out["total"] = len(report.all)
    return out

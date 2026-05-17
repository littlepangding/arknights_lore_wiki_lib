"""Char-wiki audit engine — five deterministic passes + claim parsing.

The orchestrator (`scripts/kb/audit_wiki.py`) reads a `char_v3/<file>.txt`
wiki page, runs every pass here, and then feeds each `<剧情高光>` /
`<战斗表现>` / `<trivia>` claim through `audit_claim` (one LLM call per
claim, gated). The output is one markdown report per wiki page.

This module is **pure code** — no LLM, no filesystem writes. Read-only
against the KB; the orchestrator is in charge of file I/O.

The five deterministic passes are intentionally narrow — they catch
the freestyle-audit failure modes without trying to be exhaustive:

  - `pass_tags`        — required `char_wiki_tags` present + non-empty.
  - `pass_xref`        — `<相关角色>` resolves; `<相关活动>` is a real event.
  - `pass_entity_diff` — chars at speaker/named tier in this page's
                         `<相关活动>` events but absent from `<相关角色>`
                         + `<详细介绍>` (and vice versa).
  - `pass_card_check`  — surface every deterministic card field next to
                         the wiki's `<简要介绍>` so a reviewer can spot
                         contradictions; doesn't auto-flag (the
                         per-claim LLM grounding does the actual
                         field-vs-claim comparison).
  - `pass_relation_navigation` — page-asserted relations (`<相关角色>`
                         entries) compared to the relation bake; flags
                         drift in both directions as *navigation only*
                         (the current bake has no quote field).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

from libs.core.bases import char_wiki_tags, extract_tagged_contents, story_wiki_tags
from libs.kb.query import (
    KB,
    char_alters,
    event_chars,
    get_card,
    get_event,
    relations_for_entity,
    resolve_entity,
    resolve_event,
    resolve_operator_name,
)


# Player-character / system-role names that resolve neither against
# the operator nor the entity layer but should not produce
# `unresolved_char` findings. 博士 is the doctor PC (one row per page
# would otherwise flag this on every wiki page).
XREF_NAME_ALLOWLIST: frozenset[str] = frozenset({
    "博士",
    "Doctor",
    "doctor",
})


# --- finding shape ---------------------------------------------------


Severity = Literal["error", "warn", "info"]


@dataclass(frozen=True)
class Finding:
    """One audit finding. `pass_name` matches the pass that produced it;
    `severity` lets the report sort the punch list. `detail` is a small
    dict the renderer formats verbatim — keep the keys stable for
    downstream tooling."""

    pass_name: str
    severity: Severity
    code: str
    message: str
    detail: dict


# --- wiki parsing ---------------------------------------------------


# Tag bodies the audit greps across as one "page text" haystack —
# used by entity_diff's "is this speaker actually mentioned anywhere
# on the page?" check. Built once at parse time so passes don't
# re-join.
_HAYSTACK_TAGS: tuple[str, ...] = (
    "相关角色", "详细介绍", "剧情高光", "战斗表现",
    "trivia", "简要介绍", "角色点评", "相关活动",
)
# Tags whose body is a per-line list (`name: description`); pre-parsed
# at parse_wiki time so passes don't re-split it.
_BULLETED_TAGS: tuple[str, ...] = ("相关角色", "相关活动")


@dataclass(frozen=True)
class ParsedWiki:
    """The wiki page split into its tags, plus a precomputed text
    haystack (`相关角色` + body tags joined) and per-tag bullet lists
    for the tag-list sections. `parse_wiki` populates everything once
    so the five passes don't recompute."""

    path: str
    text: str
    tags: dict[str, str]
    char_id: Optional[str]
    name: Optional[str]
    haystack: str = ""
    bulleted: dict[str, list[str]] = field(default_factory=dict)


def parse_wiki(path: Path, text: str) -> ParsedWiki:
    """Pull every char_wiki_tag body via `extract_tagged_contents` and
    surface `<ID>` / `<名称>`. `tags` carries the *first* body for each
    tag — char wikis are emitted with one block per tag by design."""
    tags: dict[str, str] = {}
    for t in char_wiki_tags:
        bodies = extract_tagged_contents(text, t)
        if bodies:
            tags[t] = bodies[0].strip()
    haystack = "\n".join(tags.get(t, "") for t in _HAYSTACK_TAGS)
    bulleted = {t: _bulleted_lines(tags.get(t, "")) for t in _BULLETED_TAGS}
    return ParsedWiki(
        path=str(path),
        text=text,
        tags=tags,
        char_id=(tags.get("ID") or "").strip() or None,
        name=(tags.get("名称") or "").strip() or None,
        haystack=haystack,
        bulleted=bulleted,
    )


# --- claim parsing -------------------------------------------------


@dataclass(frozen=True)
class ParsedClaim:
    """One claim row in a wiki section (typically `<剧情高光>`). `idx`
    is 1-based within the section. `title` is the `**bold**` prefix
    when present, else None. `prose` is everything after the title and
    before the citation, with the inline `(出自:…)` and any `> "..."`
    block normalized. `citation` is the *raw* `（出自:…）` string from
    the wiki — fed to `citations.parse` by the source-pack builder."""

    section: str
    idx: int
    title: Optional[str]
    prose: str
    citation: Optional[str]


# Block-marker patterns. The wiki's claim sections are emitted in several
# generator styles — these match any of them so `parse_claims` doesn't
# silently parse zero claims on a page whose format differs from chen's.
_NUMBERED_ITEM_RE = re.compile(r"^\s*(?:\d+|[一二三四五六七八九十]+)[.、]\s*")
_BULLET_ITEM_RE = re.compile(r"^\s*[-*]\s+")
# Standalone bold-prefixed line (`**title**`, `**title:**`, `**title（出自…）：**`).
# Matches the bold prefix at the start of a line — used as a block marker
# when the wiki generator wrote bold-heading + body-paragraph claims
# (amiya, kalts, theresa) without any numbered/bullet wrapper.
_BOLD_HEAD_RE = re.compile(r"^\s*\*\*[^*\n]+\*\*")
# Tolerant `(出自:…)` matcher — both half- and full-width parens, optional
# whitespace, both `:` variants.
_CITATION_INLINE_RE = re.compile(
    r"[（(]\s*出自[：:\s]*([^）)]+?)\s*[）)]"
)
# Trailing colon after the bold-prefix is optional — some generator
# variants put the colon *inside* the bold (`**title：**`) and others put
# it outside (`**title**：`); both should be recognised. Leading whitespace
# tolerated so this works after a marker prefix is stripped from a line
# that had leading indentation.
_TITLE_PREFIX_RE = re.compile(r"^\s*\*{1,2}([^*\n]+?)\*{1,2}\s*[:：]?\s*")


def _is_marker(line: str) -> bool:
    return bool(
        _NUMBERED_ITEM_RE.match(line)
        or _BULLET_ITEM_RE.match(line)
        or _BOLD_HEAD_RE.match(line)
    )


def parse_claims(text: str, *, section: str) -> list[ParsedClaim]:
    """Split `<剧情高光>` / `<战斗表现>` / `<trivia>` style sections into
    individual claims.

    Three block-marker shapes are recognised, in this order per line:

      1. `^\\s*\\d+[.、]` or `^\\s*[一二三…]+[.、]` — numbered item.
      2. `^\\s*[-*]\\s+` — `-`/`*` bullet (any section; the generator's
         actual output uses these in 剧情高光 and trivia too, not just
         戰斗表現).
      3. `^\\s*\\*\\*[^*]+\\*\\*` — standalone bold-prefix heading
         (`**title (出自…)：**` or `**title**`) followed by body lines.

    A block spans from one marker line to the next; pre-marker prose is
    dropped (matches the prior behaviour where unflushed lines before
    the first numbered item were skipped). When no markers fire at all,
    fall back to blank-line splitting; if there are no blank lines
    either, every non-empty line becomes its own claim (handles the
    speaker-prefixed NPC format and the line-per-claim wiki style).

    After block split, citation is extracted from anywhere in the block
    (so `**title (出自X)：**body` puts the cite back into the right slot
    even when it lived inside the bold prefix); then the title is
    extracted from the citation-stripped body.
    """
    if not text:
        return []
    lines = text.splitlines()

    marker_indices: list[int] = [i for i, ln in enumerate(lines) if _is_marker(ln)]

    if marker_indices:
        blocks: list[list[str]] = []
        for pos, start in enumerate(marker_indices):
            end = marker_indices[pos + 1] if pos + 1 < len(marker_indices) else len(lines)
            blocks.append(lines[start:end])
    else:
        blocks = []
        current: list[str] = []
        for ln in lines:
            if ln.strip():
                current.append(ln)
            else:
                if current:
                    blocks.append(current)
                    current = []
        if current:
            blocks.append(current)
        if len(blocks) <= 1:
            # No marker, no blank lines — fall back to one claim per
            # non-empty line. Matches the ifrit / extended-NPC styles.
            blocks = [[ln] for ln in lines if ln.strip()]

    out: list[ParsedClaim] = []
    idx_counter = 0
    for raw_lines in blocks:
        first = raw_lines[0]
        for re_pat in (_NUMBERED_ITEM_RE, _BULLET_ITEM_RE):
            m = re_pat.match(first)
            if m:
                first = first[m.end():]
                break
        rest = raw_lines[1:]
        body = first
        if rest:
            body = body + "\n" + "\n".join(rest)
        body = body.strip()
        if not body:
            continue

        # Pull citation first (the cite may live anywhere in the block,
        # including inside the bold prefix on amiya-style claims); then
        # peel the bold-prefix title from what remains.
        prose_no_cite, citation = _extract_citation(body)
        title, prose = _extract_title(prose_no_cite)
        if title:
            # Generator variants sometimes write the colon inside the
            # bold (`**X：**`) instead of outside; the captured title
            # carries it. Strip so the audit prompt isn't biased.
            title = title.rstrip("：:").strip() or None

        idx_counter += 1
        out.append(
            ParsedClaim(
                section=section,
                idx=idx_counter,
                title=title,
                prose=prose.strip(),
                citation=citation,
            )
        )
    return out


def _extract_title(body: str) -> tuple[Optional[str], str]:
    m = _TITLE_PREFIX_RE.match(body)
    if not m:
        return None, body
    return m.group(1).strip(), body[m.end():]


def _extract_citation(body: str) -> tuple[str, Optional[str]]:
    """Pull the *first* `(出自:…)` out of `body`. The matched group is
    returned wrapped in `（出自：…）` for downstream `citations.parse`
    (which expects a wiki-shaped string with the marker)."""
    m = _CITATION_INLINE_RE.search(body)
    if not m:
        return body, None
    cite_inner = m.group(1).strip()
    citation_raw = f"（出自：{cite_inner}）"
    prose = (body[: m.start()] + body[m.end():]).strip()
    return prose, citation_raw


# --- pass: tags --------------------------------------------------


def pass_tags(wiki: ParsedWiki) -> list[Finding]:
    """Each `char_wiki_tags` entry must be present and have a non-empty
    body. Empty / missing tags are the cheapest class of bug to catch."""
    findings: list[Finding] = []
    for t in char_wiki_tags:
        if t not in wiki.tags:
            findings.append(Finding(
                pass_name="tags", severity="error", code="missing_tag",
                message=f"required tag <{t}> is missing",
                detail={"tag": t},
            ))
            continue
        body = wiki.tags[t]
        if not body or body == "无":
            findings.append(Finding(
                pass_name="tags", severity="warn", code="empty_tag",
                message=f"tag <{t}> has empty body",
                detail={"tag": t},
            ))
    return findings


# --- pass: xref --------------------------------------------------


def _xref_resolve_char(kb: KB, name: str) -> tuple[str, Optional[dict]]:
    """Resolver chain for `<相关角色>` lookups. Returns
    `(status, detail)` where status ∈ {"resolved","ambiguous","missing"}:

      1. operator-name index — base + alter + curated alias hits.
      2. entity layer — curated NPCs + auto-seeded unknowns
         (`绩` / `颉` / 浮士德 / 凯尔希 / ...).
      3. allowlist — system names like `博士` / `Doctor`.

    `ambiguous` short-circuits — the curator needs to disambiguate
    regardless of which layer raised it. `missing` is only emitted when
    every layer in the chain comes back empty.
    """
    if name in XREF_NAME_ALLOWLIST:
        return "resolved", {"layer": "allowlist", "name": name}
    op = resolve_operator_name(kb, name)
    if op.kind == "resolved":
        return "resolved", {"layer": "operator", "char_id": op.char_id}
    if op.kind == "ambiguous":
        return "ambiguous", {"layer": "operator", "candidates": list(op.candidates)}
    ent = resolve_entity(kb, name)
    if ent.kind == "resolved":
        return "resolved", {"layer": "entity", "entity_id": ent.entity_id}
    if ent.kind == "ambiguous":
        return "ambiguous", {"layer": "entity", "candidates": list(ent.candidates)}
    return "missing", None


def pass_xref(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """`<相关角色>` names must resolve as operators (or named entities);
    `<相关活动>` names must resolve as events. Unresolved → finding so
    the curator can either fix the wiki or add an alias.

    The `<相关角色>` and `<相关活动>` sections list one entity per line,
    typically `名称：描述`. We split on `：` / `:` and take the prefix.
    Name resolution chains operator → entity → allowlist; see
    `_xref_resolve_char` for the layered logic — names like `博士`
    and curated NPCs (`特蕾西娅`, `塔露拉`) that don't sit in the
    operator table still resolve via the later layers.
    """
    findings: list[Finding] = []
    for line in wiki.bulleted.get("相关角色", []):
        for name in _split_related_names(line):
            status, detail = _xref_resolve_char(kb, name)
            if status == "ambiguous" and detail is not None:
                findings.append(Finding(
                    pass_name="xref", severity="warn", code="ambiguous_char",
                    message=f"`{name}` resolves to multiple candidates",
                    detail={"name": name, **detail},
                ))
            elif status == "missing":
                findings.append(Finding(
                    pass_name="xref", severity="warn", code="unresolved_char",
                    message=f"`{name}` does not resolve to a known operator or entity",
                    detail={"name": name},
                ))
    for line in wiki.bulleted.get("相关活动", []):
        for name in _split_related_names(line):
            res = resolve_event(kb, name)
            if res.kind == "missing":
                findings.append(Finding(
                    pass_name="xref", severity="warn", code="unresolved_event",
                    message=f"`{name}` does not resolve to a known event",
                    detail={"name": name},
                ))
            elif res.kind == "ambiguous":
                findings.append(Finding(
                    pass_name="xref", severity="warn", code="ambiguous_event",
                    message=f"`{name}` matches multiple events",
                    detail={"name": name, "candidates": list(res.candidates)},
                ))
    return findings


_CJK_RE = re.compile(r"[一-鿿]")


def _name_mentioned(names: list[str], haystack: str) -> bool:
    """Does the wiki haystack mention this character *as a name*, under
    any of its aliases?

    The wiki frequently picks an alias over the canonical display name
    (`陈晖洁` for chen, `Logos` for 逻各斯, `维什戴尔` for W). Checking
    only the canonical name produced false-positive `page_omits_source_
    speaker` floods on every operator wiki where the page uses an alias.

    Per-alias rules:
      * Multi-char alias (≥2 chars): raw substring. 2+ CJK chars rarely
        collide with body prose.
      * Single-CJK-char alias (`年`, `初`): require a non-CJK boundary
        on one side so the char only matches standalone (line start,
        bullet, comma, ASCII punct). Without this, `年` substring-matches
        inside `今年` / `年轻` / `年龄` and suppresses real omissions."""
    if not names:
        return False
    for alias in names:
        if not alias:
            continue
        if len(alias) == 1 and _CJK_RE.match(alias):
            pattern = re.compile(
                rf"(^|[^一-鿿]){re.escape(alias)}([^一-鿿]|$)"
            )
            if pattern.search(haystack) is not None:
                return True
        elif alias in haystack:
            return True
    return False


def _bulleted_lines(body: str) -> list[str]:
    """The wiki sections list one item per line; we tolerate `-` /
    numbered prefixes as well. Empty lines are stripped."""
    out: list[str] = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s:
            continue
        s = _NUMBERED_ITEM_RE.sub("", s)
        s = _BULLET_ITEM_RE.sub("", s)
        out.append(s)
    return out


def _split_related_names(line: str) -> list[str]:
    """One `<相关活动>` / `<相关角色>` line may pack several entities the
    wiki collapsed into a single bullet (`A/B/C：shared description`).
    Returns each name, stripped. Splits on `/` *outside* quoted-name
    brackets so `《墟：遗祸》/序章` keeps `墟：遗祸` intact. The colon
    separating name(s) from prose is also bracket-aware."""
    head = line
    depth = 0
    cut = -1
    for i, ch in enumerate(line):
        if ch in "《「『〈":
            depth += 1
        elif ch in "》」』〉":
            depth = max(0, depth - 1)
        elif depth == 0 and ch in "：:":
            cut = i
            break
    if cut >= 0:
        head = line[:cut]
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in head:
        if ch in "《「『〈":
            depth += 1
            buf.append(ch)
        elif ch in "》」』〉":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch == "/":
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


# --- pass: entity_diff -----------------------------------------


# Speaker-line thresholds. `WARN` is the high-confidence band where a
# missing co-speaker is almost always a real omission; `INFO` is the
# mid-band where the curator may have chosen not to mention them;
# below `INFO`, suppressed.
ENTITY_DIFF_MIN_LINES_WARN = 10
ENTITY_DIFF_MIN_LINES_INFO = 3

# When the target's max-lines in any single stage falls below this, the
# event is a *cameo for the target* — co-speaker omissions there are
# intentional curation, not bugs. A target with only deterministic /
# storyset rows (no participant line counts) bypasses this gate — the
# storyset link itself is curation.
ENTITY_DIFF_CAMEO_TARGET_LINES = 5


def pass_entity_diff(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """Compare the cast the wiki names vs the cast the source events
    actually feature.

    For every event in `<相关活动>` resolve to an event_id; then narrow
    the speaker pool to the stages the target char (or any alter)
    actually speaks in. For each surviving co-speaker, flag as `warn`
    when its max-lines-in-one-stage clears
    `ENTITY_DIFF_MIN_LINES_WARN`, `info` down to
    `ENTITY_DIFF_MIN_LINES_INFO`, and suppress below.

    Stage scoping prevents the anthology-flood: anthology events emit
    every vignette's cast in `event_chars`, but the target only
    appeared in one — so unscoped audits previously flagged every
    other vignette's speakers. Cameo events (target's max-lines below
    `ENTITY_DIFF_CAMEO_TARGET_LINES`) are skipped entirely.
    """
    findings: list[Finding] = []
    if not wiki.char_id:
        return findings
    related_events = []
    for line in wiki.bulleted.get("相关活动", []):
        for name in _split_related_names(line):
            res = resolve_event(kb, name)
            if res.kind == "resolved":
                related_events.append((name, res.event_id))

    family_ids: set[str] = {wiki.char_id}
    for c in char_alters(kb, wiki.char_id):
        family_ids.add(c.char_id)

    seen: dict[tuple[str, str], tuple[int, str, str]] = {}
    for ev_name, eid in related_events:
        # Single traversal of event_chars, bucketed by stage_idx. The
        # earlier shape did one pass to compute target_stages + then a
        # `stage_chars` call per target stage (which internally re-walks
        # event_chars), so the per-event cost was O(|stages| · |chars|).
        target_stages: set[int] = set()
        target_participant_max_lines: Optional[int] = None
        by_stage: dict[int, list] = {}
        for a in event_chars(kb, eid, min_tier="speaker"):
            if a.stage_idx is not None:
                by_stage.setdefault(a.stage_idx, []).append(a)
            if a.char_id in family_ids:
                if a.stage_idx is not None:
                    target_stages.add(a.stage_idx)
                if a.source == "participant":
                    tml = a.spoke_lines or 0
                    if target_participant_max_lines is None or tml > target_participant_max_lines:
                        target_participant_max_lines = tml
        if not target_stages:
            continue
        if (
            target_participant_max_lines is not None
            and target_participant_max_lines < ENTITY_DIFF_CAMEO_TARGET_LINES
        ):
            continue

        for sidx in target_stages:
            for a in by_stage.get(sidx, []):
                if a.char_id in family_ids:
                    continue
                mf = kb.char_manifests.get(a.char_id)
                if mf is None:
                    continue
                display = mf.get("name") or a.char_id
                aliases = list(mf.get("aliases") or [])
                if display and display not in aliases:
                    aliases.append(display)
                if _name_mentioned(aliases, wiki.haystack):
                    continue
                key = (a.char_id, eid)
                lines = a.spoke_lines or 0
                prev = seen.get(key)
                if prev is None or lines > prev[0]:
                    seen[key] = (lines, display, ev_name)

    for (cid, eid), (lines, display, ev_name) in sorted(
        seen.items(), key=lambda kv: (-kv[1][0], kv[0])
    ):
        if lines >= ENTITY_DIFF_MIN_LINES_WARN:
            severity: Severity = "warn"
        elif lines >= ENTITY_DIFF_MIN_LINES_INFO:
            severity = "info"
        else:
            continue
        findings.append(Finding(
            pass_name="entity_diff", severity=severity,
            code="page_omits_source_speaker",
            message=(
                f"`{display}` is a speaker (≥{lines} lines) in {eid} "
                f"but not mentioned on this page"
            ),
            detail={
                "missing_char": cid,
                "missing_display": display,
                "event_id": eid,
                "event_name": ev_name,
                "max_spoke_lines_in_one_stage": lines,
            },
        ))

    return findings


# --- pass: card_check -----------------------------------------


def pass_card_check(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """Surface the deterministic card alongside the wiki's `<简要介绍>`.
    Informational only — the per-claim LLM grounding does the actual
    field-vs-claim comparison. The card itself is the cheapest anchor
    a reviewer can use to sanity-check basics."""
    findings: list[Finding] = []
    if not wiki.char_id:
        return findings
    card = get_card(kb, wiki.char_id)
    if card is None:
        findings.append(Finding(
            pass_name="card_check", severity="info", code="no_card",
            message=f"no deterministic card available for {wiki.char_id}",
            detail={"char_id": wiki.char_id},
        ))
        return findings
    snippet = wiki.tags.get("简要介绍", "")[:400]
    findings.append(Finding(
        pass_name="card_check", severity="info", code="card_summary",
        message="deterministic card vs wiki summary — review for basics contradictions",
        detail={
            "char_id": wiki.char_id,
            "card_name": card.get("name"),
            "card_appellation": card.get("appellation"),
            "card_nationId": card.get("nationId"),
            "card_keys": sorted(card.keys()),
            "summary_excerpt": snippet,
        },
    ))
    return findings


# --- pass: relation_navigation -----------------------------------


def pass_relation_navigation(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """Compare page-asserted relations against the typed-relation bake.

    Page side: every `<相关角色>` entry is a relation the wiki is
    asserting (typed loosely — sibling / mentor / partner / etc.).
    Bake side: `relations_for_entity(char_id)` returns every typed
    assertion touching the char.

    Two directions of drift to flag, both as `navigation` severity
    because the current bake has no quote field — we surface them as
    leads, never as judgments:

      - `bake_missing`: a page-named char has no edge in the bake
        ("the page asserts a relation the bake doesn't see").
      - `page_missing`: the bake has an edge whose tail name the page
        never mentions ("the bake sees a relation the page omits").
    """
    findings: list[Finding] = []
    if not wiki.char_id:
        return findings
    page_names: set[str] = set()
    for line in wiki.bulleted.get("相关角色", []):
        for name in _split_related_names(line):
            page_names.add(name)
    page_names.discard("")

    # NPC pages (`extended_char_*`) have no game-data handbook and no
    # relation bake. v1 short-circuited the whole pass with a single
    # synthetic info; v2 surfaces both diminishments as named info
    # findings (so the report explains *why* the verdict context is
    # thinner) and continues — the wiki's `<相关角色>` block can still
    # be cross-referenced against the entity registry (tier C entries
    # added by v2's auto-seed). Operator-only drift checks that depend
    # on `char_manifests[wiki.char_id]` are skipped below; the pass
    # falls through to the entity_registry cross-reference at the end.
    is_npc_page = wiki.char_id.startswith("extended_char_")
    if is_npc_page:
        findings.append(Finding(
            pass_name="relation_navigation", severity="info",
            code="no_handbook",
            message="NPC page; no game-data handbook (operator-only artifact)",
            detail={"char_id": wiki.char_id},
        ))
        findings.append(Finding(
            pass_name="relation_navigation", severity="info",
            code="no_relations_bake",
            message="NPC page; relation bake is operator-only in v1",
            detail={"char_id": wiki.char_id},
        ))
        return findings

    # Pick the "other" endpoint of each edge: reverse-direction rows
    # where the page's char_id is `tail` would otherwise expose the
    # page's own display name as a missing edge. Known aliases are
    # also filtered (Kal'tsit's historical `AMa-10` handle would
    # otherwise self-leak).
    self_mf = kb.char_manifests.get(wiki.char_id) or {}
    self_display = (self_mf.get("name") or "").strip()
    self_aliases = {a for a in (self_mf.get("aliases") or []) if a}
    self_aliases.add(self_display)
    self_aliases.discard("")

    bake_rows = relations_for_entity(kb, wiki.char_id)
    bake_tail_names: set[str] = set()
    for r in bake_rows:
        if r.get("tail") == wiki.char_id:
            # reverse-direction row — the "other" endpoint is the head.
            other_id = r.get("head") or ""
            other_name = (kb.char_manifests.get(other_id) or {}).get("name")
        else:
            other_id = r.get("tail") or ""
            other_name = r.get("tail_name")
        if not other_name:
            continue
        if other_name in self_aliases:
            continue
        # Only surface page_missing leads when the bake's other endpoint
        # is a playable operator (`char_*`). Entity-layer tails
        # (`ent_*`) include factions / titles / groups like `整合运动`,
        # `雪怪小队`, `魔王` — the wiki's `<相关角色>` section is
        # explicitly for *characters*, so flagging missing factions as
        # `page_missing` is noise. Real NPC speakers still get caught
        # by entity_diff's speaker-line gate.
        if not other_id.startswith("char_"):
            continue
        bake_tail_names.add(other_name)

    # bake_missing — page asserts relations the bake doesn't reflect
    for name in sorted(page_names - bake_tail_names - self_aliases):
        findings.append(Finding(
            pass_name="relation_navigation", severity="info",
            code="bake_missing",
            message=f"page lists `{name}` in <相关角色> but the relation bake has no edge to that name",
            detail={"name": name, "page_section": "相关角色"},
        ))

    # page_missing — bake has tails not named in <相关角色>. We narrow
    # the check to that one tag (not the whole haystack): a tail
    # mentioned only inside `<剧情高光>` prose isn't *asserted* as a
    # related-char by the wiki, so the bake-vs-page contract still
    # holds and the auditor should see the omission.
    for name in sorted(bake_tail_names - page_names):
        findings.append(Finding(
            pass_name="relation_navigation", severity="info",
            code="page_missing",
            message=f"relation bake asserts an edge to `{name}` but it is not listed in <相关角色>",
            detail={"name": name},
        ))

    return findings


# --- top-level orchestration --------------------------------------


# Sections the audit treats as claim-bearing — same parser shape for all.
# 详细介绍 is prose narrative (one long paragraph per heading-block, or
# blank-line-separated paragraphs when no headings). It's at the END so
# 剧情高光 (anchored citations, highest-precision verdicts) gets the
# FIRST slots when --max-claims clips. The default --max-claims is now
# loose enough (50) that this only matters for unusually long pages.
CLAIM_SECTIONS: tuple[str, ...] = ("剧情高光", "战斗表现", "trivia", "详细介绍")


def all_claims(wiki: ParsedWiki) -> list[ParsedClaim]:
    out: list[ParsedClaim] = []
    for sec in CLAIM_SECTIONS:
        body = wiki.tags.get(sec)
        if body:
            out.extend(parse_claims(body, section=sec))
    return out


def run_deterministic_passes(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """Run all five code passes in order. The orchestrator calls this
    once; the LLM claim_grounding pass is separate (and gated)."""
    findings: list[Finding] = []
    findings.extend(pass_tags(wiki))
    findings.extend(pass_xref(wiki, kb))
    findings.extend(pass_entity_diff(wiki, kb))
    findings.extend(pass_card_check(wiki, kb))
    findings.extend(pass_relation_navigation(wiki, kb))
    return findings


# --- story-wiki parsing + passes ----------------------------------
#
# Mirror of the char-wiki shape above, but anchored on `<ID>` (event_id)
# instead of `<ID>` (char_id). The two wikis share the `parse_claims`
# marker shapes for `<剧情高光>`, so claim extraction is delegated.
#
# Story-side passes are intentionally narrow — they catch the two
# DESIGN.md:609-611 signals without trying to be exhaustive:
#
#   - `pass_story_tags`      — required `story_wiki_tags` present + non-empty.
#   - `pass_story_event`     — `<ID>` resolves to a real event_id.
#   - `pass_story_omission`  — chars at speaker tier in the event's stages
#                              but absent from `<关键人物>` + `<角色剧情概括>`
#                              + the page haystack. Signal 1 for stories.


# Tags whose body the omission pass joins into the "page mentions this
# name" haystack. Same role as `_HAYSTACK_TAGS` on the char-wiki side.
_STORY_HAYSTACK_TAGS: tuple[str, ...] = (
    "剧情总结", "剧情高光", "trivia", "关键人物", "角色剧情概括",
)
# Per-line-list tags pre-split at parse time.
_STORY_BULLETED_TAGS: tuple[str, ...] = ("关键人物", "角色剧情概括")


@dataclass(frozen=True)
class ParsedStoryWiki:
    """Story-wiki page split into its tags. `event_id` is the `<ID>`
    body (the event the story summary describes); `haystack` is every
    body tag joined for omission's mention check; `bulleted` is the
    pre-split lines of `<关键人物>` / `<角色剧情概括>`."""

    path: str
    text: str
    tags: dict[str, str]
    event_id: Optional[str]
    name: Optional[str]
    haystack: str = ""
    bulleted: dict[str, list[str]] = field(default_factory=dict)


def parse_story_wiki(path: Path, text: str) -> ParsedStoryWiki:
    """Pull every story_wiki_tag body via `extract_tagged_contents` and
    surface `<ID>` / `<活动名称>`. Same shape as `parse_wiki` for char
    pages — the orchestrator dispatches on kind."""
    tags: dict[str, str] = {}
    for t in story_wiki_tags:
        bodies = extract_tagged_contents(text, t)
        if bodies:
            tags[t] = bodies[0].strip()
    haystack = "\n".join(tags.get(t, "") for t in _STORY_HAYSTACK_TAGS)
    bulleted = {t: _bulleted_lines(tags.get(t, "")) for t in _STORY_BULLETED_TAGS}
    return ParsedStoryWiki(
        path=str(path),
        text=text,
        tags=tags,
        event_id=(tags.get("ID") or "").strip() or None,
        name=(tags.get("活动名称") or "").strip() or None,
        haystack=haystack,
        bulleted=bulleted,
    )


def pass_story_tags(wiki: ParsedStoryWiki) -> list[Finding]:
    """Each `story_wiki_tags` entry must be present and have a non-empty
    body. Same shape as `pass_tags` on the char side."""
    findings: list[Finding] = []
    for t in story_wiki_tags:
        if t not in wiki.tags:
            findings.append(Finding(
                pass_name="tags", severity="error", code="missing_tag",
                message=f"required tag <{t}> is missing",
                detail={"tag": t},
            ))
            continue
        body = wiki.tags[t]
        if not body or body == "无":
            findings.append(Finding(
                pass_name="tags", severity="warn", code="empty_tag",
                message=f"tag <{t}> has empty body",
                detail={"tag": t},
            ))
    return findings


def pass_story_event(wiki: ParsedStoryWiki, kb: KB) -> list[Finding]:
    """`<ID>` must resolve to a real event in the KB. Without this the
    rest of the story audit can't anchor anywhere."""
    findings: list[Finding] = []
    if not wiki.event_id:
        findings.append(Finding(
            pass_name="event", severity="error", code="missing_event_id",
            message="<ID> tag is missing or empty",
            detail={},
        ))
        return findings
    if get_event(kb, wiki.event_id) is None:
        findings.append(Finding(
            pass_name="event", severity="error", code="unknown_event_id",
            message=f"<ID> `{wiki.event_id}` does not resolve to a known event",
            detail={"event_id": wiki.event_id},
        ))
    return findings


# Speaker-line threshold for the story omission signal — same band as
# the char-wiki entity_diff so both audits surface "this is a real
# speaker the page never names" at consistent severity.
STORY_OMISSION_MIN_LINES_WARN = 10
STORY_OMISSION_MIN_LINES_INFO = 3


def pass_story_omission(wiki: ParsedStoryWiki, kb: KB) -> list[Finding]:
    """Signal 1 for stories: chars who *speak* in the event's stages
    but whose name (canonical or any alias) never appears in the
    page's haystack.

    Differs from the char-wiki `pass_entity_diff` in two ways:
      - No char_family bookkeeping — the story has no anchor operator.
      - The "page mentions this name" check looks in the joined
        `<关键人物>` + `<角色剧情概括>` + prose body, not just `<相关角色>`.

    Storyset / deterministic edges are skipped — those rows are
    operator-record links, not story speakers. The signal targets
    `participant` tier (real `spoke_lines`) only.
    """
    findings: list[Finding] = []
    if not wiki.event_id:
        return findings
    if get_event(kb, wiki.event_id) is None:
        return findings

    # One pass over event_chars at speaker tier; bucket by char_id with
    # max-spoke-lines across stages.
    seen: dict[str, tuple[int, str, list[str]]] = {}
    for a in event_chars(kb, wiki.event_id, min_tier="speaker"):
        if a.source != "participant":
            continue
        cid = a.char_id
        mf = kb.char_manifests.get(cid)
        if mf is None:
            continue
        display = mf.get("name") or cid
        aliases = list(mf.get("aliases") or [])
        if display and display not in aliases:
            aliases.append(display)
        lines = a.spoke_lines or 0
        prev = seen.get(cid)
        if prev is None or lines > prev[0]:
            seen[cid] = (lines, display, aliases)

    for cid, (lines, display, aliases) in sorted(
        seen.items(), key=lambda kv: (-kv[1][0], kv[0])
    ):
        if _name_mentioned(aliases, wiki.haystack):
            continue
        if lines >= STORY_OMISSION_MIN_LINES_WARN:
            severity: Severity = "warn"
        elif lines >= STORY_OMISSION_MIN_LINES_INFO:
            severity = "info"
        else:
            continue
        findings.append(Finding(
            pass_name="story_omission", severity=severity,
            code="page_omits_event_speaker",
            message=(
                f"`{display}` is a speaker (≥{lines} lines) in {wiki.event_id} "
                f"but not named anywhere on this page"
            ),
            detail={
                "missing_char": cid,
                "missing_display": display,
                "event_id": wiki.event_id,
                "max_spoke_lines_in_one_stage": lines,
            },
        ))
    return findings


# `<剧情高光>` is the only claim-bearing section in the story-wiki
# schema today (trivia is short and rarely sourceable; 剧情总结 is
# prose summary, audited as a whole rather than per-claim). The
# `parse_claims` parser shape is the same as for char pages.
STORY_CLAIM_SECTIONS: tuple[str, ...] = ("剧情高光",)


def all_story_claims(wiki: ParsedStoryWiki) -> list[ParsedClaim]:
    out: list[ParsedClaim] = []
    for sec in STORY_CLAIM_SECTIONS:
        body = wiki.tags.get(sec)
        if body:
            out.extend(parse_claims(body, section=sec))
    return out


def run_story_deterministic_passes(
    wiki: ParsedStoryWiki, kb: KB,
) -> list[Finding]:
    """Run all three story-side code passes. The orchestrator calls
    this once; the LLM claim_grounding pass is separate (and gated)."""
    findings: list[Finding] = []
    findings.extend(pass_story_tags(wiki))
    findings.extend(pass_story_event(wiki, kb))
    findings.extend(pass_story_omission(wiki, kb))
    return findings


# --- report renderer ----------------------------------------------


_SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}


def _render_findings_section(findings: list[Finding]) -> list[str]:
    """Build the `## Deterministic findings` section as a list of
    markdown lines (no terminating join)."""
    lines: list[str] = ["## Deterministic findings", ""]
    if not findings:
        lines += ["_(no deterministic findings)_", ""]
        return lines
    sorted_f = sorted(
        findings, key=lambda f: (_SEVERITY_ORDER.get(f.severity, 99), f.pass_name, f.code)
    )
    current_pass: Optional[str] = None
    for f in sorted_f:
        if f.pass_name != current_pass:
            lines += [f"### {f.pass_name}", ""]
            current_pass = f.pass_name
        lines.append(f"- **[{f.severity}/{f.code}]** {f.message}")
        for k, v in f.detail.items():
            lines.append(f"  - `{k}`: {v}")
    lines.append("")
    return lines


def _render_claims_section(claim_verdicts: list[dict]) -> list[str]:
    """Build the `## Per-claim grounding` section as a list of markdown
    lines. Identical for char and story reports — the claim envelope
    (`ParsedClaim` + verdict dict) is the same on both paths."""
    lines: list[str] = ["## Per-claim grounding", ""]
    if not claim_verdicts:
        lines += ["_(no claims audited)_", ""]
        return lines
    current_section: Optional[str] = None
    for row in claim_verdicts:
        claim: ParsedClaim = row["claim"]
        if claim.section != current_section:
            lines += [f"### {claim.section}", ""]
            current_section = claim.section
        head = f"#### {claim.section}/{claim.idx}"
        if claim.title:
            head += f" — {claim.title}"
        lines += [head, ""]
        lines.append(f"- claim: {claim.prose}")
        lines.append(f"- claimed_source: `{claim.citation or '(无)'}`")
        verdict = row.get("verdict")
        if verdict is None:
            reason = row.get("skipped_reason", "skipped")
            lines.append(f"- **skipped**: {reason}")
        else:
            lines.append(f"- verdict: **{verdict['verdict']}**")
            if verdict.get("evidence_quote"):
                lines.append(f"- evidence: `{verdict['evidence_quote']}`")
            gc = verdict.get("grounding_cite")
            if gc:
                if gc["kind"] == "event_stage":
                    cite_str = (
                        f"event:{gc['event_id']}:stage:{gc['stage_idx']:02d}:line {gc['line_no']}"
                    )
                else:
                    cite_str = (
                        f"char:{gc['char_id']}:{gc['section']}:line {gc['line_no']}"
                    )
                lines.append(f"- grounding_cite: `{cite_str}`")
            else:
                lines.append("- grounding_cite: _(no in-pack support found)_")
            if verdict.get("note"):
                lines.append(f"- note: {verdict['note']}")
            if verdict.get("parse_warnings"):
                lines.append(
                    f"- warnings: {', '.join(verdict['parse_warnings'])}"
                )
            if not verdict.get("quote_in_pack") and verdict.get("evidence_quote"):
                lines.append(
                    "- WARN: LLM cited a quote not in the source pack — treat as unverified."
                )
        lines.append("")
    return lines


def _render_report(
    *,
    path: str,
    header_rows: list[tuple[str, str]],
    timestamp: str,
    backend: Optional[str],
    model: Optional[str],
    findings: list[Finding],
    claim_verdicts: list[dict],
) -> str:
    """Shared markdown body for char + story audit reports.
    `header_rows` is the kind-specific identity block — e.g.
    `[("char_id", "char_010_chen"), ("名称", "陈")]` for char or
    `[("event_id", "act12side"), ("活动名称", "多索雷斯假日")]` for story."""
    lines: list[str] = [f"# Audit report: {path}", ""]
    for label, val in header_rows:
        # `char_id` / `event_id` go inside backticks; display names don't.
        if label.endswith("_id"):
            lines.append(f"- {label}: `{val or '?'}`")
        else:
            lines.append(f"- {label}: {val or '?'}")
    lines.append(f"- generated: {timestamp}")
    if backend or model:
        lines.append(f"- llm: backend=`{backend or '?'}` model=`{model or '?'}`")
    lines.append("")
    lines += _render_findings_section(findings)
    lines += _render_claims_section(claim_verdicts)
    return "\n".join(lines).rstrip() + "\n"


def render_report(
    wiki: ParsedWiki,
    findings: list[Finding],
    claim_verdicts: list[dict],
    *,
    timestamp: str,
    backend: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Build the char-wiki audit markdown report. `claim_verdicts` is
    a list of dicts with `claim` (ParsedClaim), `verdict`
    (ClaimVerdict|None), and optional `skipped_reason` so the
    orchestrator can declare why a claim was dropped (budget cap, no
    pack content, etc.)."""
    return _render_report(
        path=wiki.path,
        header_rows=[("char_id", wiki.char_id or ""), ("名称", wiki.name or "")],
        timestamp=timestamp, backend=backend, model=model,
        findings=findings, claim_verdicts=claim_verdicts,
    )


def render_story_report(
    wiki: ParsedStoryWiki,
    findings: list[Finding],
    claim_verdicts: list[dict],
    *,
    timestamp: str,
    backend: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Build the story-wiki audit markdown report. Header lists
    event_id + 活动名称; body shape matches `render_report`."""
    return _render_report(
        path=wiki.path,
        header_rows=[("event_id", wiki.event_id or ""), ("活动名称", wiki.name or "")],
        timestamp=timestamp, backend=backend, model=model,
        findings=findings, claim_verdicts=claim_verdicts,
    )


def summarize_findings(findings: list[Finding]) -> dict:
    """Counts by severity + pass for the orchestrator's stdout summary."""
    by_severity: dict[str, int] = {"error": 0, "warn": 0, "info": 0}
    by_pass: dict[str, int] = {}
    for f in findings:
        by_severity[f.severity] = by_severity.get(f.severity, 0) + 1
        by_pass[f.pass_name] = by_pass.get(f.pass_name, 0) + 1
    return {"by_severity": by_severity, "by_pass": by_pass, "total": len(findings)}

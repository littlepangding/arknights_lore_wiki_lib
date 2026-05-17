"""Char-wiki audit engine — five deterministic passes + claim parsing.

The orchestrator (`scripts/kb_audit_wiki.py`) reads a `char_v3/<file>.txt`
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

from libs.bases import char_wiki_tags, extract_tagged_contents
from libs.kb.query import (
    KB,
    event_chars,
    get_card,
    relations_for_entity,
    resolve_event,
    resolve_operator_name,
)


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


_NUMBERED_ITEM_RE = re.compile(r"^(?:\d+|[一二三四五六七八九十]+)[.、]\s*")
_BULLET_ITEM_RE = re.compile(r"^[-*]\s+")
# Tolerant block-split: either a `1.` / `1、` line, a `-` / `*` bullet, or a
# blank line followed by a `>` block. We split on numbered lines and
# group the following content with them.
_CITATION_INLINE_RE = re.compile(
    r"[（(]\s*出自[：:\s]*([^）)]+?)\s*[）)]"
)
_TITLE_PREFIX_RE = re.compile(r"^\*{1,2}([^*\n]+?)\*{1,2}\s*[:：]\s*")


def parse_claims(text: str, *, section: str) -> list[ParsedClaim]:
    """Split `<剧情高光>` / `<战斗表现>` / `<trivia>` style sections into
    individual claims. The grammar is informal; we split on numbered
    items (`1.`, `2.`, …) at line start. Each item's body is everything
    until the next numbered item (collecting any `>` blockquote and
    inline `(出自:…)` along the way).

    Sub-bullet behaviour is *section-conditional*. In `<战斗表现>` the
    numbered parent is a category and each `-` line is its own claim
    with its own citation, so we split. Elsewhere (`<剧情高光>` /
    `<trivia>`) the `-` lines are continuation of the parent's narrative
    and should not be split out — splitting there leaves the parent's
    citation orphaned.
    """
    if not text:
        return []
    lines = text.splitlines()
    blocks: list[tuple[Optional[int], list[str]]] = []
    current: list[str] = []
    current_idx: Optional[int] = None
    split_sub_bullets = section == "战斗表现"

    def _flush() -> None:
        if current:
            blocks.append((current_idx, list(current)))

    counter = 0
    for line in lines:
        m_num = _NUMBERED_ITEM_RE.match(line)
        m_bul = (
            _BULLET_ITEM_RE.match(line)
            if split_sub_bullets and current_idx is not None
            else None
        )
        if m_num:
            _flush()
            counter += 1
            current_idx = counter
            current = [line[m_num.end():]]
        elif m_bul:
            _flush()
            counter += 1
            current_idx = counter
            current = [line[m_bul.end():]]
        else:
            current.append(line)
    _flush()

    out: list[ParsedClaim] = []
    for idx_in_block, raw_lines in blocks:
        if idx_in_block is None:
            continue
        body = "\n".join(raw_lines).strip()
        if not body:
            continue
        title, prose_with_cite = _extract_title(body)
        prose, citation = _extract_citation(prose_with_cite)
        out.append(
            ParsedClaim(
                section=section,
                idx=idx_in_block,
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


def pass_xref(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """`<相关角色>` names must resolve as operators (or named entities);
    `<相关活动>` names must resolve as events. Unresolved → finding so
    the curator can either fix the wiki or add an alias.

    The `<相关角色>` and `<相关活动>` sections list one entity per line,
    typically `名称：描述`. We split on `：` / `:` and take the prefix."""
    findings: list[Finding] = []
    for line in wiki.bulleted.get("相关角色", []):
        name = line.split("：", 1)[0].split(":", 1)[0].strip()
        if not name:
            continue
        res = resolve_operator_name(kb, name)
        if res.kind == "ambiguous":
            findings.append(Finding(
                pass_name="xref", severity="warn", code="ambiguous_char",
                message=f"`{name}` resolves to multiple operators",
                detail={"name": name, "candidates": list(res.candidates)},
            ))
        elif res.kind == "missing":
            findings.append(Finding(
                pass_name="xref", severity="warn", code="unresolved_char",
                message=f"`{name}` does not resolve to a known operator",
                detail={"name": name},
            ))
    for line in wiki.bulleted.get("相关活动", []):
        name = line.split("：", 1)[0].split(":", 1)[0].strip()
        if not name:
            continue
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


# --- pass: entity_diff -----------------------------------------


def pass_entity_diff(wiki: ParsedWiki, kb: KB) -> list[Finding]:
    """Compare the cast the wiki names vs the cast the source events
    actually feature.

    For every event in `<相关活动>` we resolve to an event_id, pull
    `event_chars` at `named` tier, and check whether each prominent
    char (other than the wiki's subject) is mentioned anywhere in the
    page. A speaker-tier char missing from `<相关角色>` and the body
    text is a likely omission (the 黑蓑 / `main_6` failure mode)."""
    findings: list[Finding] = []
    if not wiki.char_id:
        return findings
    related_events = []
    for line in wiki.bulleted.get("相关活动", []):
        name = line.split("：", 1)[0].split(":", 1)[0].strip()
        if not name:
            continue
        res = resolve_event(kb, name)
        if res.kind == "resolved":
            related_events.append((name, res.event_id))

    # Dedup by (char_id, event_id) — `event_chars` returns one row per
    # stage where the char speaks, but the finding is event-scoped:
    # "this prominent speaker in event X is missing from the page."
    # Keep the *highest-speaker-count* row so the report can show how
    # prominent the omission is.
    seen: dict[tuple[str, str], tuple[int, str, str]] = {}
    for ev_name, eid in related_events:
        for a in event_chars(kb, eid, min_tier="speaker"):
            if a.char_id == wiki.char_id:
                continue
            mf = kb.char_manifests.get(a.char_id)
            if mf is None:
                continue
            display = mf.get("name") or a.char_id
            if display and display in wiki.haystack:
                continue
            key = (a.char_id, eid)
            lines = a.spoke_lines or 0
            prev = seen.get(key)
            if prev is None or lines > prev[0]:
                seen[key] = (lines, display, ev_name)

    for (cid, eid), (lines, display, ev_name) in sorted(
        seen.items(), key=lambda kv: (-kv[1][0], kv[0])
    ):
        findings.append(Finding(
            pass_name="entity_diff", severity="warn",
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
    page_names: set[str] = {
        line.split("：", 1)[0].split(":", 1)[0].strip()
        for line in wiki.bulleted.get("相关角色", [])
    }
    page_names.discard("")

    bake_rows = relations_for_entity(kb, wiki.char_id)
    bake_tail_names: set[str] = set()
    for r in bake_rows:
        n = r.get("tail_name")
        if n:
            bake_tail_names.add(n)

    # bake_missing — page asserts relations the bake doesn't reflect
    for name in sorted(page_names - bake_tail_names):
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
CLAIM_SECTIONS: tuple[str, ...] = ("剧情高光", "战斗表现", "trivia")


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


# --- report renderer ----------------------------------------------


_SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}


def render_report(
    wiki: ParsedWiki,
    findings: list[Finding],
    claim_verdicts: list[dict],
    *,
    timestamp: str,
    backend: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Build the markdown report. `claim_verdicts` is a list of dicts
    with `claim` (ParsedClaim), `verdict` (ClaimVerdict|None), and
    optional `skipped_reason` so the orchestrator can declare why a
    claim was dropped (budget cap, no pack content, etc.)."""
    lines: list[str] = []
    lines.append(f"# Audit report: {wiki.path}")
    lines.append("")
    lines.append(f"- char_id: `{wiki.char_id or '?'}`")
    lines.append(f"- 名称: {wiki.name or '?'}")
    lines.append(f"- generated: {timestamp}")
    if backend or model:
        lines.append(f"- llm: backend=`{backend or '?'}` model=`{model or '?'}`")
    lines.append("")

    # deterministic findings
    lines.append("## Deterministic findings")
    lines.append("")
    if not findings:
        lines.append("_(no deterministic findings)_")
        lines.append("")
    else:
        sorted_f = sorted(
            findings, key=lambda f: (_SEVERITY_ORDER.get(f.severity, 99), f.pass_name, f.code)
        )
        current_pass: Optional[str] = None
        for f in sorted_f:
            if f.pass_name != current_pass:
                lines.append(f"### {f.pass_name}")
                lines.append("")
                current_pass = f.pass_name
            lines.append(f"- **[{f.severity}/{f.code}]** {f.message}")
            for k, v in f.detail.items():
                lines.append(f"  - `{k}`: {v}")
        lines.append("")

    # claim grounding
    lines.append("## Per-claim grounding")
    lines.append("")
    if not claim_verdicts:
        lines.append("_(no claims audited)_")
        lines.append("")
    else:
        current_section: Optional[str] = None
        for row in claim_verdicts:
            claim: ParsedClaim = row["claim"]
            if claim.section != current_section:
                lines.append(f"### {claim.section}")
                lines.append("")
                current_section = claim.section
            head = f"#### {claim.section}/{claim.idx}"
            if claim.title:
                head += f" — {claim.title}"
            lines.append(head)
            lines.append("")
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
    return "\n".join(lines).rstrip() + "\n"


def summarize_findings(findings: list[Finding]) -> dict:
    """Counts by severity + pass for the orchestrator's stdout summary."""
    by_severity: dict[str, int] = {"error": 0, "warn": 0, "info": 0}
    by_pass: dict[str, int] = {}
    for f in findings:
        by_severity[f.severity] = by_severity.get(f.severity, 0) + 1
        by_pass[f.pass_name] = by_pass.get(f.pass_name, 0) + 1
    return {"by_severity": by_severity, "by_pass": by_pass, "total": len(findings)}

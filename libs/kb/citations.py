"""Best-effort parser for wiki `（出自…）` citation strings.

The wiki citation grammar is *irregular* — survey of `arknights_lore_wiki/
data/char_v3/*.txt` finds ~1500 unique surface forms, mixing:

  - parenthesis widths:        `（…）` half/full-width, also `(…)`
  - quote / brace styles:      `《X》`, `"X"`, `"X"`, bare
  - kind markers:              `活动剧情`, `活动`, `主线剧情`, `干员档案`,
                               `干员语音`, `模组`, `档案`, etc., often elided
  - separators:                `/`, `·`, ` - `, `章节"X"`, `章节"X"`
  - suffix annotations:        `剧情`, `章节`, `档案总结`, `相关trivia`,
                               `剧情总结`, `正文`
  - multi-target:              `(出自X；Y；Z)` joined with `；` `、` `；`

Rather than perfect-parsing all of this, the parser is *best effort* —
it extracts what it can into a structured `CitationHints` and marks
per-slot parse status (`kind`, `name`, `sub`). The audit engine
downstream treats every hint as a *candidate* — it falls back to grep
or LLM grounding when the parse is partial.

Three canonical citation kinds today:

  - `event_stage`     — raw `<章节>` text from an event (the default;
                        survives any 剧情/章节/no-suffix form)
  - `event_summary`   — the *baked* event summary or any 总结/trivia ref
  - `char_section`    — a handbook section (`客观履历`, `基础档案`,
                        `干员招聘文本`, voice / archive lines)
  - `module`          — an operator-module description block

Plus the sentinel `unknown` when the parser found a citation marker but
couldn't pin down the kind. (Use the `raw` string to re-examine.)

No LLM. Pure regex + table lookup. Deterministic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Optional


CitationKind = Literal[
    "event_stage",
    "event_summary",
    "char_section",
    "module",
    "unknown",
]


@dataclass(frozen=True)
class CitationHints:
    """One (best-effort) parse of a wiki citation segment.

    `notes` accumulates ad-hoc warnings (multi-target splits, mid-citation
    prose, unrecognized suffixes). Per-slot success is derived: a slot
    is "parsed" iff its value made it out of the parser as non-None
    (the parser only returns a value when it recognized the surface)."""

    raw: str
    kind: Optional[CitationKind] = None
    kind_surface: Optional[str] = None
    name: Optional[str] = None
    sub: Optional[str] = None
    notes: tuple[str, ...] = ()

    @property
    def kind_parsed(self) -> bool:
        return self.kind is not None and self.kind != "unknown"

    @property
    def name_parsed(self) -> bool:
        return self.name is not None

    @property
    def sub_parsed(self) -> bool:
        return self.sub is not None


# --- normalization tables -------------------------------------------------


# Half-width / full-width punctuation we strip to a canonical form before
# parsing — keeping originals would force every regex below to enumerate
# both widths.
_BRACKETS_PAIRS = (("（", "）"), ("(", ")"), ("【", "】"), ("[", "]"))
_QUOTE_OPEN = "“\"《「『〈"
_QUOTE_CLOSE = "”\"》」』〉"
# Canonical (opener, closer) pairs the wiki uses to wrap names / quotes.
# Same-char pairs (ASCII `"`, `'`) are deliberately *not* listed here —
# they're handled separately by `_balance_ascii_quotes` (citations) and
# by `_clean_quote`'s same-char branch (audit_claim). Sharing this list
# keeps the two modules from drifting on which CJK pairs to recognize.
QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("《", "》"),
    ("「", "」"),
    ("『", "』"),
    ("〈", "〉"),
    ("“", "”"),
    ("‘", "’"),
)
# Both 《》 and "" / "" appear; we normalize the *quote pair* to '《》'
# internally so the name extractor only needs one rule.
# CJK quote / bracket variants — each has a *distinct* open and close
# code point, so a one-pass translate is correct. ASCII `"` is a single
# code point (U+0022) used for both open and close — handled separately
# by `_balance_ascii_quotes`, which pairs successive occurrences.
_QUOTE_NORMALIZE = str.maketrans({
    opener: "《" for opener, _ in QUOTE_PAIRS if opener != "《"
} | {
    closer: "》" for _, closer in QUOTE_PAIRS if closer != "》"
})


# Hard sentence-terminator regex. Used by both `audit_claim` (to split
# LLM evidence quotes into fragments for grounding fallback) and
# `source_pack` (to split multi-fact claims into chunks for chunk-max
# overlap scoring). Splits on Chinese full-stop / semicolon / newline /
# ellipsis only — intra-sentence punctuation (`，'、`) stays inside the
# segment. Shared here so the two modules don't drift on which markers
# count as terminators.
SENTENCE_TERMINATOR_RE = re.compile(r"[\n。；;]|\.{3,}|……")


def _balance_ascii_quotes(s: str) -> str:
    """Pair-balance ASCII `"`: 1st → `《`, 2nd → `》`, 3rd → `《`, etc.
    Run *after* the CJK normalize so the subsequent quoted-name regex
    only needs to know about `《`/`》`. Unpaired trailing quote is
    treated as an opener (no harm — the regex won't match)."""
    out: list[str] = []
    next_is_open = True
    for c in s:
        if c == "\"":
            out.append("《" if next_is_open else "》")
            next_is_open = not next_is_open
        else:
            out.append(c)
    return "".join(out)


_LEAD = re.compile(r"^\s*出自[\s:：]*")
# Multi-cite separators (semicolons, commas, 等); 、 too.
_MULTI_CITE = re.compile(r"[；;、]+")
# Hard suffix annotations the wiki appends to disambiguate event_summary
# from event_stage (`相关trivia`, `剧情总结`, `档案总结`). Order matters —
# longer keys first so we don't half-match.
_SUFFIX_TO_KIND: list[tuple[str, CitationKind]] = [
    ("剧情总结", "event_summary"),
    ("档案总结", "event_summary"),
    ("相关trivia", "event_summary"),
    ("trivia", "event_summary"),
    ("章节", "event_stage"),
    ("剧情", "event_stage"),
    ("正文", "event_stage"),
    ("模组描述", "module"),
]

# Kind markers (longest first so `活动剧情` wins over `活动`).
_KIND_MARKERS: list[tuple[str, CitationKind]] = [
    ("活动剧情", "event_stage"),
    ("主线剧情", "event_stage"),
    ("活动总结", "event_summary"),
    ("干员档案", "char_section"),
    ("干员语音", "char_section"),
    ("干员资料", "char_section"),
    ("干员招聘文本", "char_section"),
    ("干员模组", "module"),
    ("模组", "module"),
    ("活动", "event_stage"),
]

# Handbook-section surfaces — when the *name* matches one of these, the
# kind becomes `char_section` regardless of any preceding marker (it's a
# bare cite like `（出自"客观履历"）` or `（出自《基础档案》）`).
_CHAR_SECTION_NAMES = frozenset({
    "客观履历",
    "干员招聘文本",
    "基础档案",
    "晋升记录",
    "综合体检测试",
    "档案资料一",
    "档案资料二",
    "档案资料三",
    "档案资料四",
    "干员档案",
    "干员语音",
    "招聘文本",
    "干员资料",
    "近期档案",
})


# --- public API -----------------------------------------------------------


def parse(text: str) -> list[CitationHints]:
    """Top-level entry: handles brackets, multi-target separators, and
    delegates each segment to `parse_one`. Returns `[]` if the input
    has no `出自` marker at all (it's not a citation, just prose).

    Multi-target citations (the wiki occasionally writes `（出自X；Y；
    Z）` with one prefix and several targets) produce one `CitationHints`
    per segment. Each segment is normalized independently by `parse_one`."""
    if not text or "出自" not in text:
        return []
    body = _LEAD.sub("", _strip_brackets(text), count=1)
    if not body.strip():
        return []
    return [
        parse_one(seg.strip(), raw=text if i == 0 else seg)
        for i, seg in enumerate(_MULTI_CITE.split(body))
        if seg.strip()
    ]


def parse_one(segment: str, raw: Optional[str] = None) -> CitationHints:
    """Parse a single citation segment (no `出自` prefix, no outer
    brackets). The `raw` argument lets callers preserve the original
    string when iterating multi-target citations; defaults to `segment`."""
    if raw is None:
        raw = segment
    seg = _balance_ascii_quotes(segment.translate(_QUOTE_NORMALIZE)).strip()

    kind: Optional[CitationKind] = None
    kind_surface: Optional[str] = None
    suffix_kind: Optional[CitationKind] = None

    # Strip trailing suffix annotations *first* so they don't pollute
    # the name extractor (e.g. `怀黍离》剧情总结` → name=怀黍离 + suffix
    # event_summary).
    for suf, k in _SUFFIX_TO_KIND:
        if seg.endswith(suf):
            suffix_kind = k
            seg = seg[: -len(suf)].rstrip(" ，、")
            break

    for surface, k in _KIND_MARKERS:
        if seg.startswith(surface):
            kind = k
            kind_surface = surface
            # Strip any of the wiki's kind-name separators after the
            # marker: `/`, `·`, ` - `, plus full/half-width colons.
            # `（出自活动：苦难摇篮）` would otherwise carry the colon
            # into the name slot and the resolver would miss the event.
            seg = re.sub(r"^[/·:：\s\-]+", "", seg[len(surface):])
            break

    if kind is None and suffix_kind is not None:
        kind = suffix_kind

    name, sub, notes = _extract_name_and_sub(seg)

    # A bare handbook-section name (`《基础档案》`) implies char_section
    # regardless of any preceding marker — overrides earlier hints.
    if name and name in _CHAR_SECTION_NAMES:
        kind = "char_section"

    # `kind="unknown"` is the "we saw a target but couldn't pin the
    # kind" state; distinct from `kind=None` ("nothing parsable at all").
    if kind is None and (name is not None or sub is not None):
        kind = "unknown"

    return CitationHints(
        raw=raw,
        kind=kind,
        kind_surface=kind_surface,
        name=name,
        sub=sub,
        notes=tuple(notes),
    )


# --- internals ------------------------------------------------------------


def _strip_brackets(text: str) -> str:
    """Strip one matched outer bracket pair (any of the supported widths).
    The wiki sometimes nests prose inside the citation; we keep that prose
    and let `parse_one` decide whether anything inside is parsable."""
    s = text.strip()
    for opener, closer in _BRACKETS_PAIRS:
        if s.startswith(opener) and s.endswith(closer):
            return s[len(opener): -len(closer)]
    return s


_QUOTED_NAME = re.compile(r"《([^《》]+)》")
_SEPARATORS = re.compile(r"[/·]| - ")
_SUB_CHAPTER_WRAP = re.compile(r"^章节\s*《([^《》]+)》\s*$")


def _clean_sub(s: str) -> str:
    """Unwrap a `章节《Y》` or `《Y》` sub-locator to just `Y`; otherwise
    strip trailing/leading `《》` chars left over from quote-balance."""
    s = s.strip()
    m = _SUB_CHAPTER_WRAP.match(s)
    if m:
        return m.group(1).strip()
    return s.strip("《》")


def _extract_name_and_sub(seg: str) -> tuple[Optional[str], Optional[str], list[str]]:
    """Pull a name + optional sub-locator out of a (post-marker) segment.
    Returns `(name, sub, notes)`; either string is `None` when the
    parser couldn't locate that slot. `notes` captures structural
    oddities (mid-citation prose tails) that the audit engine may want
    to surface but the parser couldn't classify.

    Two main shapes:
      1. `《X》[…/Y]` — quoted name, optional sub after `/` or `·` or ` - `.
      2. `X/Y` or `X·Y` or bare `X` — plain text, first separator splits.

    The middle dot `·` is ambiguous: `主线·苦难摇篮` (= kind divider) vs
    `0X·乱局` (= sub-locator). The kind marker has already been peeled
    by `parse_one`, so any remaining `·` is treated as sub."""
    seg = seg.strip()
    if not seg:
        return None, None, []

    notes: list[str] = []

    m = _QUOTED_NAME.search(seg)
    if m:
        inside = m.group(1)
        sep_match = _SEPARATORS.search(inside)
        if sep_match:
            name = inside[: sep_match.start()].strip().strip("《》")
            sub = _clean_sub(inside[sep_match.end():])
            return (name or None, sub or None, notes)
        name = inside.strip()
        tail = seg[m.end():].strip()
        if tail:
            tail_sep = _SEPARATORS.match(tail)
            if tail_sep:
                return (name or None, _clean_sub(tail[tail_sep.end():]) or None, notes)
            chapter_match = re.search(r"章节\s*《([^《》]+)》", tail)
            if chapter_match:
                return (name or None, chapter_match.group(1).strip() or None, notes)
            notes.append(f"tail_after_name: {tail!r}")
        return (name or None, None, notes)

    sep_match = _SEPARATORS.search(seg)
    if sep_match:
        name = seg[: sep_match.start()].strip().strip("《》")
        sub = _clean_sub(seg[sep_match.end():])
        return (name or None, sub or None, notes)

    return (seg.strip("《》") or None, None, notes)

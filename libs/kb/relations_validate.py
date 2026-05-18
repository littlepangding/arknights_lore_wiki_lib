"""Post-bake substring validation for relation quotes.

The PR5 bake prompt requires the LLM to emit `quote` as verbatim text
copied from a labelled handbook section. Nothing in the bake pipeline
enforces that contract — when the handbook is empty (or the LLM drifts
into "general AK knowledge" mode), it can produce schema-grounded but
content-fabricated rows. The IS-mode reserve-operator audit (DECISIONS
2026-05-18) caught one obvious case; this validator catches the rest.

Approach: for each row in `kb/relations/chars/<cid>.jsonl`, concatenate
the source char's handbook (profile + archive + voice), normalize away
all whitespace from both sides, and check the quote against it.

Ellipsis is treated as elision, not as a literal character: a quote
written `<chunk-A>……<chunk-B>` matches if both chunk-A and chunk-B
appear as substrings of the handbook. This is the LLM's actual
behaviour when "verbatim" overruns its preferred response length —
without this allowance the validator drowns in truncation noise (~20%
of grounded rows carry ellipsis in our corpus) and the real
fabrications get buried.

Whitespace is stripped before substring matching; every other
character (punctuation, quote marks) must match exactly. A quote that
fails this after ellipsis-splitting is either fabricated, paraphrased
beyond truncation, or copied with normalization drift — all of which
the contract forbids.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from libs.kb import paths
from libs.kb.relations_bake import read_char_handbook


# Sequence of `…` (U+2026) or runs of 3+ ASCII dots, optionally
# interleaved. The LLM emits all of `…`, `……`, `...`, `......` —
# treat any of them as a single elision marker.
_ELLIPSIS_RE = re.compile(r"(?:…+|\.{3,})+")


@dataclass
class QuoteMiss:
    char_id: str
    row_index: int
    type: str
    tail_name: str | None
    source_section: str | None
    quote: str
    handbook_empty: bool
    # Diagnostics: which split-chunks of the quote were missing.
    # When `had_ellipsis=False` this is the whole normalized quote.
    had_ellipsis: bool = False
    chunks_total: int = 1
    chunks_unmatched: list[str] = field(default_factory=list)


@dataclass
class ValidateReport:
    chars_checked: int
    rows_checked: int
    rows_grounded: int
    misses: list[QuoteMiss]

    @property
    def rows_with_quote(self) -> int:
        return self.rows_grounded

    @property
    def miss_rate(self) -> float:
        return len(self.misses) / self.rows_grounded if self.rows_grounded else 0.0


def _normalize(text: str) -> str:
    """Strip every whitespace character (ASCII + ideographic space)."""
    return "".join(text.split()).replace("　", "")


def _split_on_ellipsis(quote: str) -> tuple[list[str], bool]:
    """Split a quote on ellipsis markers and normalize each chunk.
    Returns (non-empty chunks, had_ellipsis)."""
    had_ellipsis = bool(_ELLIPSIS_RE.search(quote))
    parts = [_normalize(p) for p in _ELLIPSIS_RE.split(quote)]
    return [p for p in parts if p], had_ellipsis


def validate_char(
    kb_root: Path, char_id: str, rows: list[dict]
) -> tuple[list[QuoteMiss], int]:
    """Return (misses, rows_with_non_empty_quote) for one char."""
    sections = read_char_handbook(kb_root, char_id)
    normalized_handbook = _normalize("\n".join(text for _, text in sections))
    handbook_empty = not normalized_handbook

    misses: list[QuoteMiss] = []
    grounded = 0
    for i, row in enumerate(rows):
        quote = row.get("quote")
        if not isinstance(quote, str):
            continue
        chunks, had_ellipsis = _split_on_ellipsis(quote)
        if not chunks:
            continue
        grounded += 1
        unmatched = [c for c in chunks if c not in normalized_handbook]
        if unmatched:
            misses.append(
                QuoteMiss(
                    char_id=char_id,
                    row_index=i,
                    type=row.get("type", "?"),
                    tail_name=row.get("tail_name"),
                    source_section=row.get("source_section"),
                    quote=quote,
                    handbook_empty=handbook_empty,
                    had_ellipsis=had_ellipsis,
                    chunks_total=len(chunks),
                    chunks_unmatched=unmatched,
                )
            )
    return misses, grounded


def iter_char_files(relations_root: Path) -> Iterator[tuple[str, Path]]:
    chars_dir = paths.relations_chars_root(relations_root)
    for path in sorted(chars_dir.glob("char_*.jsonl")):
        yield path.stem, path


def validate_all(kb_root: Path, relations_root: Path) -> ValidateReport:
    misses: list[QuoteMiss] = []
    chars = 0
    rows_total = 0
    rows_grounded = 0
    for char_id, path in iter_char_files(relations_root):
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        chars += 1
        rows_total += len(rows)
        char_misses, char_grounded = validate_char(kb_root, char_id, rows)
        rows_grounded += char_grounded
        misses.extend(char_misses)
    return ValidateReport(
        chars_checked=chars,
        rows_checked=rows_total,
        rows_grounded=rows_grounded,
        misses=misses,
    )

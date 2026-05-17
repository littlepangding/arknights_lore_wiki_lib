"""LLM verdict on a frozen source_pack — the one LLM step in Plan B.

The pack (from `libs.kb.source_pack`) is the LLM's *entire* context.
The LLM emits `<判断> <证据> <说明>` per `docs/PROMPTS.md` P3b/P4 — and
crucially, the `<证据>` quote is code-rechecked against the pack's
text bodies before the verdict is accepted. A verdict whose quote
doesn't appear in the pack lands as `quote_in_pack=False`; the
auditor downstream surfaces it as unverified rather than trusting the
LLM's recall.

No "look elsewhere" hook: the prompt explicitly forbids citing
anything outside the pack, and the recheck enforces it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, Literal, Optional

from libs.core.bases import extract_tagged_contents
from libs.kb.citations import QUOTE_PAIRS as _CITATION_QUOTE_PAIRS
from libs.kb.citations import SENTENCE_TERMINATOR_RE
from libs.kb.source_pack import SourcePack
from libs.core.llm_clients import LLMClient, query_with_validated_tags


# Fuzzy-match threshold for the post-LLM evidence recheck. The exact
# (normalised) substring match fires first; this fallback catches the
# whitespace / punctuation / ellipsis drift the LLM commonly introduces
# when re-quoting CJK prose.
QUOTE_FUZZY_RATIO = 0.85
# Below this length the fuzzy fallback is disabled — short fragments
# match too readily under SequenceMatcher and would false-positive.
QUOTE_FUZZY_MIN_LEN = 8


# --- public types -----------------------------------------------------


Verdict = Literal["有依据", "无依据", "不确定", "malformed"]


AUDIT_REQUIRED_TAGS: list[str] = ["判断", "证据", "说明"]


@dataclass(frozen=True)
class GroundingCite:
    """Where the rechecked quote was found in the pack. `kind` matches
    the §WS-3 grounding-cite taxonomy: `event_stage` or `char_section`.
    `line_no` is 1-indexed within the chunk's `text`."""

    kind: Literal["event_stage", "char_section"]
    event_id: Optional[str] = None
    stage_idx: Optional[int] = None
    stage_name: Optional[str] = None
    char_id: Optional[str] = None
    section: Optional[str] = None
    line_no: int = 0
    line_text: str = ""


@dataclass(frozen=True)
class ClaimVerdict:
    claim: str
    verdict: Verdict
    evidence_quote: Optional[str]
    note: Optional[str]
    quote_in_pack: bool
    grounding_cite: Optional[GroundingCite]
    raw_response: str
    model: Optional[str]
    backend: Optional[str]
    parse_warnings: tuple[str, ...]


# --- prompt construction --------------------------------------------


SYSTEM_PROMPT_AUDIT = (
    "你是一个明日方舟剧情资料审核员。"
    "你的任务是判断一份维基条目里的具体描述是否能在我们提供的原文片段中找到直接支持。"
    "你严格根据我们提供的片段判断，不引申、不补全、不引用片段以外的资料。"
)


USER_PROMPT_AUDIT = """以下是关于明日方舟一条维基描述的核查任务。

【待核查描述】
{claim}

【相关上下文】
{context_summary}

【可参照的原文片段】
{evidence_bundle}

请使用以下格式输出：

<判断>
有依据 / 无依据 / 不确定
</判断>

<证据>
原文片段中支持该描述的最直接简短引用。**只能引用上面【可参照的原文片段】中实际出现的字句**，不能改写、不能合并、不能引用片段以外的资料。无则写"无"。
</证据>

<说明>
不超过60字。说明判断依据：如"有依据"，指出在哪一段（章节名或档案名）找到；如"无依据"，说明片段里相反的事实或为何无法佐证；如"不确定"，说明片段不足以判断。
</说明>

【硬性要求】
- 严格使用简体中文。
- 不要在输出标签外添加内容。
- 如果片段中根本没有提及该描述涉及的对象，判"不确定"（片段不足），而不是"无依据"。
- 如果片段与描述存在事实矛盾，判"无依据"并在<说明>里点明矛盾。
- 不要把对片段的合理时间/因果归纳判为"无依据"。
- 当待核查描述是一段叙事散文（包含多个具体事实），请在<说明>中分别点出哪些事实有依据、哪些无依据、哪些不确定，并优先指出可能存在的事件张冠李戴（例如将甲活动的剧情挪到乙活动里叙述）。不要只给整段一个笼统判断。

【判断带的区分（务必区分"不确定"与"无依据"）】
- 例 A：描述声称"魔王承诺成为锚点"，但提供的原文片段中根本没有出现"锚点"二字，也没有任何与锚点对应的承诺。
  → 正确判定：**不确定**（片段不足以核实，不能据此否认事实）。
- 例 B：描述声称"魔王承诺成为锚点"，而提供的原文片段中魔王明确做出了另一种承诺（例如"承诺成为引路人"），与描述存在事实矛盾。
  → 正确判定：**无依据**（片段与描述相矛盾）。
- 区分要点：片段"未提及"≠"片段说相反"。前者是不确定，后者才是无依据。
"""


def _format_context_summary(pack: SourcePack) -> str:
    bits: list[str] = []
    if pack.char_name and pack.char_id:
        family = ""
        if pack.char_family and len(pack.char_family) > 1:
            family = f"（同操作员组：{','.join(pack.char_family)}）"
        bits.append(f"主体干员：{pack.char_name} [{pack.char_id}]{family}")
    if pack.event_id and not pack.char_id:
        # Story-anchored pack: surface the event so the LLM knows which
        # corpus chunk the claim is supposed to ground against.
        bits.append(f"主体事件：{pack.event_name or '?'} [{pack.event_id}]")
    if pack.claimed_source:
        bits.append(f"维基声称来源：{pack.claimed_source.raw}")
        for h in pack.claimed_source.hints:
            if h.resolution is not None:
                bits.append(f"  - 已解析：{h.resolution}")
            else:
                bits.append(f"  - 未解析（{h.unresolved_reason}）：{h.raw}")
    if not bits:
        bits.append("（无附加上下文）")
    return "\n".join(bits)


def _format_evidence_bundle(pack: SourcePack) -> str:
    """Concatenate every text body in the pack with section markers.
    The LLM is told these are *all* the materials it may quote from."""
    out: list[str] = []
    for s in pack.candidate_stages:
        head = (
            f"=== 章节: event={s.event_id} stage={s.stage_idx:02d}"
            f" name={s.stage_name or '?'}"
        )
        if s.truncated:
            head += f" (截断到{s.char_count}字)"
        head += " ==="
        out.append(head)
        out.append(s.text.rstrip())
        out.append("")
    for h in pack.handbook:
        out.append(
            f"=== 干员档案: {h.char_name} [{h.char_id}] / {h.section} ==="
        )
        out.append(h.text.rstrip())
        out.append("")
    if not out:
        return "（无可参照片段。）"
    return "\n".join(out).rstrip()


def build_audit_prompt(pack: SourcePack) -> tuple[str, str]:
    """`(system_prompt, user_prompt)`. The user prompt embeds the
    claim + context summary + every pack body. No raw JSON — the LLM
    sees prose with section headers it can cite by name."""
    user = USER_PROMPT_AUDIT.format(
        claim=pack.claim,
        context_summary=_format_context_summary(pack),
        evidence_bundle=_format_evidence_bundle(pack),
    )
    return SYSTEM_PROMPT_AUDIT, user


# --- verdict parsing -------------------------------------------------


# Substring tokens, scanned in order. Uncertain wins first because
# `不确定` would otherwise overlap with `不` → negation path. Negative
# tokens are scanned next so `没有依据` / `不支持` map correctly before
# `有依据` or `支持` can grab them.
_UNCERTAIN_TOKENS = ("不确定", "待定", "未知", "无法判断", "不能判断")
_NEGATIVE_TOKENS = (
    "没有依据", "不具有依据", "不是有依据", "没依据", "无依据",
    "不支持", "未支持",
)
_POSITIVE_TOKENS = ("有依据", "支持")
# Any of these chars, paired with `依据` or `支持` later in the string,
# flips a would-be positive verdict to negative — covers LLM phrasings
# like `这条描述并不是有依据的` or `没有任何依据` where the negation and
# the keyword are interleaved with prose.
_NEGATION_CHARS = frozenset("没不未非绝")


# Markers in the LLM's <说明> that classify a 无依据 verdict as
# "片段不足/未提及" (absence) rather than "与片段矛盾" (contradiction).
# Per the prompt contract, absence-only findings should be 不确定, not
# 无依据. We post-route when the LLM violated this rule.
# Canonical trigger: cetsyr 剧情高光/5 (note: `原文片段中未出现"锚点"
# 表述...无法核实`) — pure absence framing the LLM mislabeled 无依据.
_ABSENCE_MARKERS: tuple[str, ...] = (
    "未出现", "未包含", "未提及", "未见", "并未描述", "未直接",
    "未明确", "无法核实", "资料不足", "片段不足", "片段未",
    "未在", "没有出现", "没有提及", "没有描述", "无相关描述",
    "未涉及", "片段中找不到", "片段中无", "未予以描述",
)

# Markers that indicate a real contradiction with the pack (the LLM
# is correctly judging 无依据). When present, the downgrade is
# SUPPRESSED — `事实矛盾` / `相反` / `与原文不符` mean the pack says
# the opposite, which is a valid 无依据. Kept narrow to avoid eating
# absence-talk: bare `却` or `实际上` are too broad and appear in
# `片段提到X，却没有提到Y`-style absence notes too.
# Canonical trigger: cqbw 剧情高光/1 Scout 假死 (note: `原文明确指出
# Scout已死，而非描述所说的"假死"，存在事实矛盾`) — must stay 无依据.
_CONTRADICTION_MARKERS: tuple[str, ...] = (
    "矛盾", "相反", "事实不符", "事实矛盾", "与原文不符",
    "与片段不符", "明确指出", "原文写道", "原文明确", "而非",
)


def _normalize_verdict(raw: str) -> Verdict:
    """Tolerate minor LLM drift on the verdict word — strip whitespace
    + punctuation, then scan token tables. Uncertain wins first; then
    negative tokens (so `没有依据` doesn't fall into the `有依据` arm);
    then positive tokens. A negation char anywhere preceding `依据` or
    `支持` re-routes a positive hit to negative."""
    s = re.sub(r"[\s。,，.!！?？：:、；;]+", "", raw).strip()
    if not s:
        return "malformed"
    if any(tok in s for tok in _UNCERTAIN_TOKENS):
        return "不确定"
    if any(tok in s for tok in _NEGATIVE_TOKENS):
        return "无依据"
    has_negation = any(c in _NEGATION_CHARS for c in s)
    for tok in _POSITIVE_TOKENS:
        idx = s.find(tok)
        if idx >= 0:
            if any(c in _NEGATION_CHARS for c in s[:idx]):
                return "无依据"
            return "有依据"
    if "依据" in s or "支持" in s:
        # Bare 依据/支持 with a negation char anywhere is the LLM
        # phrasing `…没有任何依据`, `没什么支持` — keyword without the
        # canonical `有依据` form. Trust the negation.
        if has_negation:
            return "无依据"
        return "有依据"
    if "无" in s:
        return "无依据"
    if "有" in s and not has_negation:
        return "有依据"
    return "malformed"


# Distinct-pair delimiters come from the shared canonical list in
# `citations.QUOTE_PAIRS` so the audit and the citation parser can't
# drift. Same-char ASCII pairs are appended locally — citations handles
# those via `_balance_ascii_quotes` instead.
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = _CITATION_QUOTE_PAIRS + (
    ('"', '"'),
    ("'", "'"),
)


def _clean_quote(raw: str) -> Optional[str]:
    """Strip outer wrapping quote *pairs* + leading wiki blockquote `>`.

    Only strips a wrapping pair when (a) both ends carry the matching
    delimiter and (b) the delimiter doesn't appear in between — so a
    legitimate `《罗德岛实战手册》第三章` keeps its `《》` instead of
    losing the opener (the old global `strip(_QUOTE_STRIP)` ate any
    of those chars regardless of pairing). Returns `None` for the
    explicit `无` (`<证据>无</证据>`) or empty."""
    s = raw.strip()
    if not s or s == "无":
        return None
    s = re.sub(r"^\s*>\s*", "", s, count=1).strip()
    while True:
        stripped = False
        for opener, closer in _QUOTE_PAIRS:
            if (
                s.startswith(opener)
                and s.endswith(closer)
                and len(s) > len(opener) + len(closer)
            ):
                inner = s[len(opener) : -len(closer)]
                # Only strip when the *same* pair doesn't appear mid-string;
                # otherwise we're peeling a legitimate quoted-title within
                # the evidence. Same-char pairs (ASCII `"`, `'`) get the
                # straight-no-other check via `opener not in inner`.
                if opener == closer:
                    if opener not in inner:
                        s = inner.strip()
                        stripped = True
                        break
                elif opener not in inner and closer not in inner:
                    s = inner.strip()
                    stripped = True
                    break
        if not stripped:
            break
    return s or None


# Longest-key-first so `……` collapses to a single `...` before the
# single-char `…` rule ever runs (otherwise `……` becomes `......` and
# the LLM's `...` no longer substring-matches).
_PUNCT_NORMALIZE: tuple[tuple[str, str], ...] = (
    ("……", "..."),
    ("──", "-"),
    ("…", "..."),
    ("，", ","), ("。", "."), ("：", ":"), ("；", ";"),
    ("？", "?"), ("！", "!"),
    ("（", "("), ("）", ")"),
    ("「", '"'), ("」", '"'),
    ("『", '"'), ("』", '"'),
    ("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'),
    ("—", "-"), ("–", "-"),
    ("·", ""),
    ("　", " "),
    ("\xa0", " "),
)

# One regex disjunction across every key — `_PUNCT_RE.sub(...)` scans
# the string once instead of running ~20 sequential `replace()` calls
# (each a full-string scan). Longest first via the sort so `……` wins
# over `…` regardless of dict ordering.
_PUNCT_MAP: dict[str, str] = dict(_PUNCT_NORMALIZE)
_PUNCT_RE: re.Pattern = re.compile(
    "|".join(re.escape(k) for k in sorted(_PUNCT_MAP, key=len, reverse=True))
)
_DOT_RUN_RE: re.Pattern = re.compile(r"\.{3,}")
_WHITESPACE_RE: re.Pattern = re.compile(r"\s+")


def _normalize_for_match(text: str) -> str:
    """Map full-width punctuation to half-width, drop all whitespace,
    Unicode NFKC. Whitespace is removed rather than collapsed because
    the LLM frequently inserts a space after Chinese punctuation that
    the pack doesn't have.

    NFKC runs *after* our explicit replacements because NFKC expands
    `…` (U+2026) to three half-width dots — `……` would NFKC to
    `......` (six dots) and no longer match the LLM's `...`. Collapsing
    `……` → `...` first, then NFKC, keeps both sides aligned."""
    if not text:
        return ""
    s = _PUNCT_RE.sub(lambda m: _PUNCT_MAP[m.group(0)], text)
    s = unicodedata.normalize("NFKC", s)
    s = _DOT_RUN_RE.sub("...", s)
    s = _WHITESPACE_RE.sub("", s)
    return s


@dataclass(frozen=True)
class _NormalizedBody:
    """Per-body normalisation cached once per `_find_grounding` call.
    The LLM verdict-recheck is the hot path; without this, every body
    line is re-normalised three times (exact-line, whole-body, fuzzy
    passes) per quote."""

    raw_lines: tuple[str, ...]
    norm_lines: tuple[str, ...]
    norm_body: str


def _prepare_body(text: str) -> _NormalizedBody:
    raw_lines = tuple(text.splitlines())
    norm_lines = tuple(_normalize_for_match(line) for line in raw_lines)
    norm_body = _normalize_for_match(text)
    return _NormalizedBody(raw_lines=raw_lines, norm_lines=norm_lines, norm_body=norm_body)


# Structural delimiters the LLM commonly uses to join multiple
# non-contiguous source lines into one `<证据>` block. Each substring
# between delimiters is rechecked independently in fragment mode —
# without this, evidence like `line1\nline2` fails the recheck even
# though both lines are in the pack (the source has speaker turns
# between them so the joined form isn't a contiguous substring).
#
# `。`/`.` (sentence terminators) also split: the LLM frequently
# Minimum fragment length for fragment-mode matching. Short fragments
# (`好啊`, `是的`) match too readily and would false-positive the
# grounding cite onto an unrelated line. The LLM smushes consecutive
# same-speaker dialogue lines by dropping both the newline AND the
# repeated `阿米娅:` prefix into `阿米娅: line1。line2。line3`;
# splitting at `SENTENCE_TERMINATOR_RE` recovers each sentence as its
# own fragment that substrings cleanly against the source line.
QUOTE_FRAGMENT_MIN_LEN = 6


def _split_evidence_fragments(quote: str) -> list[str]:
    """Break the LLM's `<证据>` block on structural delimiters and keep
    only fragments long enough to ground meaningfully. The whole quote
    is tried first by the caller; this fallback is only invoked when
    the joined form misses."""
    parts: list[str] = []
    for raw in SENTENCE_TERMINATOR_RE.split(quote):
        s = raw.strip().strip('"“”\'‘’《》「」『』')
        if len(s) >= QUOTE_FRAGMENT_MIN_LEN:
            parts.append(s)
    return parts


def _find_grounding(pack: SourcePack, quote: str) -> Optional[GroundingCite]:
    """Search every pack body for `quote`. Order per body: (1) normalised
    exact substring on each line, (2) normalised exact substring on the
    whole body (handles LLM-wrapped multi-line quotes), (3) fuzzy line
    match (`SequenceMatcher >= QUOTE_FUZZY_RATIO`) when the quote is
    long enough that fuzz won't false-positive. The returned `line_no`
    is the 1-indexed line in the chunk's `text` that actually contains
    the match.

    If the whole quote misses on every pack body, re-try with the quote
    split on structural delimiters (`\\n`, `；`, `……`/`...`). The LLM
    commonly concatenates 2–3 non-contiguous dialogue lines into one
    evidence block — each line is in the pack but the joined string
    isn't a substring of any single body."""
    if not quote:
        return None
    hit = _ground_one(pack, quote)
    if hit is not None:
        return hit
    fragments = _split_evidence_fragments(quote)
    if not fragments or (len(fragments) == 1 and fragments[0] == quote.strip()):
        return None
    for frag in fragments:
        hit = _ground_one(pack, frag)
        if hit is not None:
            return hit
    return None


def _ground_one(pack: SourcePack, quote: str) -> Optional[GroundingCite]:
    """Single-pass grounding for one quote string (whole evidence OR
    one fragment of it). Returns the first hit across stages then
    handbook bodies, or None."""
    norm_q = _normalize_for_match(quote)
    needle = norm_q.lower() if any(c.isascii() and c.isalpha() for c in norm_q) else norm_q
    needle_is_lower = needle != norm_q
    if not needle:
        return None
    # Hoisted once per quote — `set_seq1` per body line reuses the
    # quote's index instead of rebuilding it.
    matcher = SequenceMatcher(autojunk=False, b=needle)

    for s in pack.candidate_stages:
        hit = _line_containing_normalized(
            _prepare_body(s.text), needle, needle_is_lower, matcher,
        )
        if hit is not None:
            line_no, line_text = hit
            return GroundingCite(
                kind="event_stage",
                event_id=s.event_id,
                stage_idx=s.stage_idx,
                stage_name=s.stage_name,
                line_no=line_no,
                line_text=line_text,
            )
    for h in pack.handbook:
        hit = _line_containing_normalized(
            _prepare_body(h.text), needle, needle_is_lower, matcher,
        )
        if hit is not None:
            line_no, line_text = hit
            return GroundingCite(
                kind="char_section",
                char_id=h.char_id,
                section=h.section,
                line_no=line_no,
                line_text=line_text,
            )
    return None


def _line_containing_normalized(
    body: _NormalizedBody,
    needle: str,
    needle_is_lower: bool,
    matcher: SequenceMatcher,
) -> Optional[tuple[int, str]]:
    """Scan a pre-normalised body for `needle`. Per-line exact match →
    whole-body exact match → per-line fuzzy match. Returns
    `(line_no, raw_line_text)` so the report shows the verbatim line."""
    for i, norm_line in enumerate(body.norm_lines, start=1):
        haystack = norm_line.lower() if needle_is_lower else norm_line
        if needle in haystack:
            return i, body.raw_lines[i - 1]
    norm_body = body.norm_body
    body_hay = norm_body.lower() if needle_is_lower else norm_body
    if needle in body_hay:
        # The LLM wrapped a single source line into multi-line quoted
        # form — pin to the first body line whose normalised form is
        # a substring of the needle (or line 1 if we can't locate it).
        for i, norm_line in enumerate(body.norm_lines, start=1):
            haystack = norm_line.lower() if needle_is_lower else norm_line
            if haystack and haystack in needle:
                return i, body.raw_lines[i - 1]
        return 1, (body.raw_lines[0] if body.raw_lines else "")
    if len(needle) < QUOTE_FUZZY_MIN_LEN:
        return None
    best_ratio = 0.0
    best_idx = -1
    needle_len = len(needle)
    len_ceiling = max(needle_len, 1) * 0.6
    for i, norm_line in enumerate(body.norm_lines, start=1):
        if not norm_line or abs(len(norm_line) - needle_len) > len_ceiling:
            continue
        a = norm_line.lower() if needle_is_lower else norm_line
        matcher.set_seq1(a)
        ratio = matcher.ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = i
    if best_ratio >= QUOTE_FUZZY_RATIO and best_idx >= 0:
        return best_idx, body.raw_lines[best_idx - 1]
    return None


def parse_response(
    pack: SourcePack,
    body: str,
    *,
    model: Optional[str] = None,
    backend: Optional[str] = None,
) -> ClaimVerdict:
    """Pure-code: read `<判断>`/`<证据>`/`<说明>` out of `body`, normalize
    the verdict, code-recheck the evidence quote against the pack.
    `body` is what `query_with_validated_tags` returned (tags already
    validated; this function trusts that contract).

    Surfaces parse warnings as a tuple — `malformed_verdict` when the
    verdict word didn't normalize, `quote_not_in_pack` when the LLM's
    `<证据>` couldn't be located. The auditor treats both as "do not
    accept blindly."
    """
    warnings: list[str] = []

    verdict_blocks = extract_tagged_contents(body, "判断")
    evidence_blocks = extract_tagged_contents(body, "证据")
    note_blocks = extract_tagged_contents(body, "说明")

    verdict = _normalize_verdict(verdict_blocks[0]) if verdict_blocks else "malformed"
    if verdict == "malformed":
        warnings.append("malformed_verdict")

    evidence_raw = evidence_blocks[0] if evidence_blocks else ""
    note = note_blocks[0].strip() if note_blocks else None
    quote = _clean_quote(evidence_raw)

    # Post-LLM verdict-band routing: the prompt asks the LLM to judge
    # `不确定` (not `无依据`) when the pack is silent on the topic, but
    # gemini-flash frequently violates this. If the verdict is `无依据`
    # AND the note phrases the finding as absence-from-pack (e.g.
    # "片段未提及锚点") without any contradiction marker, route to
    # `不确定` and emit a warning so the auditor sees the auto-downgrade.
    if verdict == "无依据" and note:
        has_absence = any(m in note for m in _ABSENCE_MARKERS)
        has_contradiction = any(m in note for m in _CONTRADICTION_MARKERS)
        if has_absence and not has_contradiction:
            verdict = "不确定"
            warnings.append("verdict_downgraded_to_uncertain")

    grounding = _find_grounding(pack, quote) if quote else None
    quote_in_pack = grounding is not None
    if quote and not quote_in_pack:
        warnings.append("quote_not_in_pack")

    return ClaimVerdict(
        claim=pack.claim,
        verdict=verdict,
        evidence_quote=quote,
        note=note,
        quote_in_pack=quote_in_pack,
        grounding_cite=grounding,
        raw_response=body,
        model=model,
        backend=backend,
        parse_warnings=tuple(warnings),
    )


# --- top-level dispatcher --------------------------------------------


def audit_claim(
    pack: SourcePack,
    client: LLMClient,
    *,
    model: Optional[str] = None,
    backend_label: str = "",
    query_fn: Optional[
        Callable[[LLMClient, str, str, list[str]], str]
    ] = None,
) -> ClaimVerdict:
    """Run one LLM call, parse, recheck. `query_fn` defaults to
    `query_with_validated_tags`; tests pass a stub returning canned
    response bodies so no network/process call happens."""
    system, user = build_audit_prompt(pack)
    if query_fn is None:
        body = query_with_validated_tags(
            client,
            system,
            user,
            AUDIT_REQUIRED_TAGS,
            model=model,
            archive_label="audit_claim",
        )
    else:
        body = query_fn(client, system, user, AUDIT_REQUIRED_TAGS)
    return parse_response(pack, body, model=model, backend=backend_label)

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
from dataclasses import dataclass
from typing import Callable, Literal, Optional

from libs.bases import extract_tagged_contents
from libs.kb.source_pack import SourcePack
from libs.llm_clients import LLMClient, query_with_validated_tags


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
"""


def _format_context_summary(pack: SourcePack) -> str:
    bits: list[str] = []
    if pack.char_name and pack.char_id:
        family = ""
        if pack.char_family and len(pack.char_family) > 1:
            family = f"（同操作员组：{','.join(pack.char_family)}）"
        bits.append(f"主体干员：{pack.char_name} [{pack.char_id}]{family}")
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


_VERDICT_NORMALIZE = {
    "有依据": "有依据",
    "有": "有依据",
    "支持": "有依据",
    "无依据": "无依据",
    "无": "无依据",
    "不支持": "无依据",
    "不确定": "不确定",
    "待定": "不确定",
    "未知": "不确定",
}


def _normalize_verdict(raw: str) -> Verdict:
    """Tolerate minor LLM drift on the verdict word — strip whitespace
    + punctuation, then map. An unrecognized verdict surfaces as
    `malformed` so the auditor knows the LLM didn't follow protocol."""
    s = re.sub(r"[\s。,，.!！?？：:、；;]+", "", raw).strip()
    if s in _VERDICT_NORMALIZE:
        return _VERDICT_NORMALIZE[s]
    for key, mapped in _VERDICT_NORMALIZE.items():
        if s.startswith(key) or key in s:
            return mapped
    return "malformed"


# Distinct-pair delimiters come from the shared canonical list in
# `citations.QUOTE_PAIRS` so the audit and the citation parser can't
# drift. Same-char ASCII pairs are appended locally — citations handles
# those via `_balance_ascii_quotes` instead.
from libs.kb.citations import QUOTE_PAIRS as _CITATION_QUOTE_PAIRS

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


def _find_grounding(pack: SourcePack, quote: str) -> Optional[GroundingCite]:
    """Substring-search every pack body. The recheck is *exact* in CJK
    (most claims are CJK-only); ASCII match is case-insensitive. The
    returned `line_no` is the 1-indexed line in the chunk's `text` that
    actually contains the quote — multi-line quotes pin to the first
    line that overlaps."""
    needle_lower = quote.lower() if any(c.isascii() and c.isalpha() for c in quote) else None
    for s in pack.candidate_stages:
        hit = _line_containing(s.text, quote, needle_lower)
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
        hit = _line_containing(h.text, quote, needle_lower)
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


def _line_containing(
    body: str, quote: str, needle_lower: Optional[str]
) -> Optional[tuple[int, str]]:
    """Linear scan: the first line of `body` that contains `quote`
    (exact for CJK, case-insensitive lower for ASCII-bearing quotes)."""
    if not quote:
        return None
    for i, line in enumerate(body.splitlines(), start=1):
        haystack = line.lower() if needle_lower else line
        needle = needle_lower or quote
        if needle in haystack:
            return i, line
    # Fallback: the LLM may have wrapped a single line into a multi-line
    # quote (or trimmed a leading `「`). Try the whole body as one string
    # before declaring no-match.
    body_h = body.lower() if needle_lower else body
    needle_b = needle_lower or quote
    if needle_b in body_h:
        # Return the line where the match starts.
        offset = body_h.index(needle_b)
        line_no = body[:offset].count("\n") + 1
        line_text = body.splitlines()[line_no - 1] if body else ""
        return line_no, line_text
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

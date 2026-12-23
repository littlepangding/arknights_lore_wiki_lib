"""Post-processing of the published wiki text (no LLM, no game data).

1. `clean_placeholders`: script placeholders left in LLM output, e.g. `Dr.{@nickname}` -> 博士.
2. `find_refs` / `link_stories`: which story a source note （出自 主线《慈悲灯塔》） or a 《story》 mention points to.

The page text itself stays plain. The answers live in one side file, `data/story_refs.json`:

    {"char_v3/char_002_amiya": {"慈悲灯塔": "main_14", ...}, ...}

i.e. per page, the title as written there -> story id. Per page because a few stories share a title. The page compiler
(libs/ui.py) turns them into links; without the file it renders exactly as before.
"""
import json
import os
import re
from pathlib import Path

REFS_FILE = "story_refs.json"
CITE = re.compile(r"（出自[^（）\n]*(?:（[^（）\n]*）[^（）\n]*)*[）】]")
MENTION = re.compile(r"《([^《》\n]{1,40})》")
_LINK = re.compile(r"\[[^\[\]\n]*\]\([^()\n]*\)")


def clean_placeholders(text):
    """Idempotent. `Dr.{@nickname}`, `{@nickname}博士` and `{@nickname}` all become 博士; `{@nbs}` a space."""
    text = re.sub(r"Dr\.?\s*\{@nickname\}(?:\s*博士)?", "博士", text, flags=re.I)
    text = re.sub(r"\{@nickname\}(?:\s*博士)?", "博士", text, flags=re.I)
    return re.sub(r"\{@nbs\}", " ", text, flags=re.I)


def norm(title):
    """Titles compared without spaces, quotes and the many middle dots."""
    return re.sub(r"[\s·・‧•.．\"'“”‘’「」『』]", "", title).replace("，", ",").replace("！", "!").replace("？", "?").replace("：", ":").lower()


def page_files(data, sub):
    """Wiki pages of data/<sub>, without cached prompts and retired files."""
    return sorted(f for f in (Path(data) / sub).glob("*.txt") if not f.name.startswith(("prompt", "depre")))


def tag(text, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", text, re.S)
    return m.group(1).strip() if m else ""


def story_titles(data):
    """normalised title -> {story id}"""
    out = {}
    for f in page_files(data, "stories"):
        title = tag(f.read_text(encoding="utf-8"), "活动名称").replace("\n", "")
        if title:
            out.setdefault(norm(title), set()).add(f.stem)
    return out


def _candidates(cite):
    """Possible story titles inside one source note, as written: 《X》 first, then the parts of `X/stage 行动前`."""
    inner = re.sub(r"^（出自\s*[:：]?|[）】]$", "", cite)
    quoted = MENTION.findall(inner)
    parts = [p.strip() for q in quoted for p in ([q] + re.split(r"[/／]", q))]
    for piece in re.split(r"[；;、]", MENTION.sub("", inner)):
        piece = re.sub(r"^\s*(主线|活动|干员密录|故事集|密录|支线)\s*[:：/／·]?\s*", "", piece).strip()
        parts += [piece] + [w.strip() for w in re.split(r"[/／]", piece)]
        parts += [piece[:m.start()].strip() for m in re.finditer(r"[·\s（]", piece)]      # 画中人·拙山, 淬火尘霾 11-10
    return [p for p in dict.fromkeys(parts) if p]


def find_refs(text, titles, own="", char=""):
    """(title as written -> story id, source notes without a story) for one page's data text.

    `own`: the page's story id on a story page; `char`: the page's file name on a character page.
    """
    listed = {norm(re.split(r"[:：]", l, maxsplit=1)[0].strip(" -*")) for l in tag(text, "相关活动").splitlines()}

    def pick(title):
        ids = titles.get(norm(title), set()) - {own}
        if len(ids) > 1:                                          # a shared title: the operator's own record, or no link
            code = char.split("_")[-1]
            ids = {i for i in ids if code and i.startswith(f"story_{code}_")}
        return next(iter(ids)) if len(ids) == 1 else None

    refs, lost = {}, []
    for line in tag(text, "相关活动").splitlines():                 # shared titles in the page's own story list
        title = re.split(r"[:：]", line, maxsplit=1)[0].strip(" -*")
        if len(titles.get(norm(title), ())) > 1 and pick(title):
            refs[title] = pick(title)
    for m in CITE.finditer(text):
        hits = {c: pick(c) for c in _candidates(m.group(0))}
        hits = {c: i for c, i in hits.items() if i}
        refs.update(hits)
        if not hits:
            lost.append(m.group(0))
    for m in MENTION.finditer(text):
        i = pick(m.group(1))
        # on a character page a 《title》 counts only if the page lists that story: many titles are ordinary words
        if i and (own or norm(m.group(1)) in listed):
            refs.setdefault(m.group(1), i)
    return dict(sorted(refs.items())), lost


def link_stories(md, refs, prefix="../stories/", ext=".md"):
    """Markdown with 《title》 and the titles inside source notes linked; existing links are left alone."""
    if not refs:
        return md

    def outside_links(text, fn):
        out, at = [], 0
        for m in _LINK.finditer(text):
            out += [fn(text[at:m.start()]), m.group(0)]
            at = m.end()
        return "".join(out + [fn(text[at:])])

    def to(title):
        return f"[{title}]({prefix}{refs[title]}{ext})"

    names = "|".join(re.escape(t) for t in sorted(refs, key=len, reverse=True))
    md = outside_links(md, lambda s: re.sub(rf"《({names})》", lambda m: f"《{to(m.group(1))}》", s))
    return CITE.sub(lambda c: c.group(0) if "](" in c.group(0) else re.sub(names, lambda m: to(m.group(0)), c.group(0), count=1), md)


def load_refs(data):
    path = os.path.join(data, REFS_FILE)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)

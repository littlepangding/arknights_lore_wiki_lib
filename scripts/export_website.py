"""Export the published wiki (arknights_lore_wiki/docs/*.md) as a self-contained static website.

    .venv/bin/python -m scripts.export_website [--wiki-path ...] [--out dist/website] [--base-url https://.../] [--index]
                                                 [--assets tmp/site_assets]

Run after scripts.compile_website. Reads docs/ only and never writes to the wiki repo; no game data and no LLM needed.
All links are relative, so the output works under any path; page paths equal GitHub Pages' (char_v3/X.html, stories/X.html).
Version 1 character pages (docs/chars) are left out: they are no longer updated.
Pictures and game facts are optional (--assets, made by scripts.fetch_site_assets); without them the site is text only.
Search engines are refused unless --index is given (which also writes sitemap.xml).
"""
import argparse
import collections
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from markdown_it import MarkdownIt

from libs.core import bases

ASSETS = Path(__file__).resolve().parent.parent / "website"
GH = "https://github.com/littlepangding/arknights_lore_wiki"
BASE_URL = "https://arknightswiki.com/"
MAKERS = [  # name, video title, address: shown on the home page and in the footer
    ("胖小丁kira", "我做了一个明日方舟剧情wiki", "https://www.bilibili.com/video/BV1gdJ7zqESe/"),
    ("Mr_日天", "PRTS.chat剧情检索站发布啦，小刻来了也能看懂舟和终的剧情！", "https://www.bilibili.com/video/BV1ypCXzJEHw/"),
]
CLASS_ORDER = ("vanguard", "guard", "defender", "sniper", "caster", "medic", "supporter", "specialist")
V1 = re.compile(r"\(\[v1\]\([^)]*\)\)")
E = html.escape


def build(wiki, out, base=BASE_URL, indexable=False, assets=None, clean_urls=False):
    """Write the website into `out` (rebuilt from scratch) and return a report."""
    wiki, out = Path(wiki).resolve(), Path(out).resolve()
    docs = wiki / "docs"
    if out.exists() and any(out.iterdir()) and not (out / "search.json").exists():
        raise SystemExit(f"{out} is not an earlier export; refusing to replace it")
    base = base.rstrip("/") + "/"
    assets = Path(assets) if assets else None
    if assets and not (assets / "meta.json").exists():
        raise SystemExit(f"no meta.json in {assets}: run scripts.fetch_site_assets first")
    pics = {k: {f.stem: f for f in (assets / k).glob("*.webp")} if assets else {} for k in ("avatar", "class", "camp", "event")}
    meta = json.loads((assets / "meta.json").read_text(encoding="utf-8")) if assets else {"chars": {}, "stories": {}}
    faces = {i: f for i, f in pics["avatar"].items() if i not in meta.get("rejected", [])}
    md = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table")
    problems = collections.Counter(); bad = []

    def git(*a): return subprocess.run(["git", "-C", str(wiki), *a], capture_output=True, text=True, check=True).stdout.strip()
    COMMIT, DATE = git("rev-parse", "--short", "HEAD"), git("log", "-1", "--format=%cs")

    # tag on styles, scripts and data files: changes with them, so browsers may cache them for long
    stamp = hashlib.md5(COMMIT.encode())
    for f in sorted(ASSETS.iterdir()) + ([assets / "meta.json"] if assets else []) + [Path(__file__)]:
        stamp.update(f.read_bytes())
    tag = stamp.hexdigest()[:10]

    def load(kind):
        pages = {}
        for f in sorted((docs / kind).glob("*.md")):
            t = V1.sub("", f.read_text(encoding="utf-8"))
            title = re.search(r"^# (.+)$", t, re.M).group(1).strip()
            cut = re.search(r"^## ", t, re.M)
            body = t[cut.start():] if cut else ""
            if not body: problems["empty page"] += 1; bad.append(f"empty {kind}/{f.stem}")
            pages[f.stem] = {"title": title, "body": body}
        return pages

    chars, stories = load("char_v3"), load("stories")

    def sections(name):
        found, cur = [], None
        for line in (docs / name).read_text(encoding="utf-8").splitlines():
            h = re.match(r"^(#{2,3}) (.+?)\s*(?:\(共计:\d+\))?\s*$", line)
            if h: cur = (h.group(2), []); found.append(cur); continue
            if cur: cur[1].extend(re.findall(r"\]\((?:char_v3|stories)/([^)]+)\.md\)", line))
        return [(n, list(dict.fromkeys(i))) for n, i in found if i]

    def listed(secs, pages, what):
        seen, groups = set(), []
        for n, ids in secs:
            ids = [i for i in ids if i in pages and i not in seen]
            seen |= set(ids)
            if ids: groups.append((n, ids))
        rest = [i for i in pages if i not in seen]
        if rest: problems[f"{what} not in the repo's index"] += len(rest); groups.append(("未归类", rest))
        return groups

    char_secs, story_secs = listed(sections("char_index.md"), chars, "characters"), listed(sections("story_index.md"), stories, "stories")
    num = lambda i: [int(x) for x in re.findall(r"\d+", i)] or [999]
    story_secs = [(n, sorted(ids, key=num) if n == "主线" else ids) for n, ids in story_secs]
    split = []
    for n, ids in story_secs:                      # 「其他」 holds the operator records and the rest: shown apart
        rec = [i for i in ids if n == "其他" and i.startswith("story_")]
        if rec: split += [("干员密录", rec)] + ([("其他活动", [i for i in ids if i not in set(rec)])] if len(rec) < len(ids) else [])
        else: split.append((n, ids))
    story_secs = split

    for i, p in chars.items():
        m = re.search(r"^## 其他名称\s*\n(.*?)(?=^## )", p["body"], re.S | re.M)
        p["alias"] = [a.strip() for a in re.split(r"[;；\n]", m.group(1)) if a.strip()] if m else []
        if m: p["body"] = p["body"][:m.start()] + p["body"][m.end():]
        m = re.search(r"^## 简要介绍\s*\n+(.+)$", p["body"], re.M)
        p["lead"] = re.sub(r"[*]|\[([^\]]*)\]\([^)]*\)", lambda k: k.group(1) or "", m.group(1)) if m else ""
    cast = collections.defaultdict(list)
    order = [i for _, ids in char_secs for i in ids]
    for i in order:
        for s in dict.fromkeys(re.findall(r"\]\(\.\./stories/([^)]+)\.md\)", chars[i]["body"])): cast[s].append(i)

    def render(kind, body, where):
        def link(m):
            t = m.group(1)
            if re.match(r"https?:", t): return m.group(0)
            path = (docs / kind / t).resolve()
            k, s = path.parent.name, path.stem
            pages = {"char_v3": chars, "stories": stories}.get(k)
            if pages is None or s not in pages:
                problems["broken link removed"] += 1; bad.append(f"{where} -> {t}"); return "](#dead)"
            return f"](../{k}/{s}.html)"
        body = re.sub(r"\]\(([^)\s]+)\)", link, body)
        h = md.render(body)
        h = re.sub(r'<a href="#dead">(.*?)</a>', r"\1", h)
        h = h.replace("&lt;i&gt;", "<i>").replace("&lt;/i&gt;", "</i>")
        toc = []
        def head(m):
            toc.append(m.group(1)); return f'<h2 id="s{len(toc)}">{m.group(1)}</h2>'
        return re.sub(r"<h2>(.*?)</h2>", head, h), toc

    def face(i, up):
        """The portrait, or the name's first character on a plate for someone who has none. Decorative: the name is beside it."""
        if i in faces:
            return f'<img class="face" src="{up}avatar/{i}.webp" alt="" width="160" height="160" loading="lazy">'
        return f'<span class="face" aria-hidden="true">{E(chars[i]["title"][0])}</span>' if i in chars else ""

    def plain(t):
        """Markdown as running text, for descriptions and hover cards."""
        t = re.sub(r"^#.*$", "", t, flags=re.M)
        return re.sub(r"\s+", " ", re.sub(r"[*]|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", t)).strip()

    def rows(h):
        """`- **[X](x)**：text` (related characters, activities) -> a two-column row; other list items are left alone."""
        h = re.sub(r"<li>\s*(?:<p>)?<strong>(.*?)</strong>\s*[：:]\s*(.*?)(?:</p>)?\s*</li>", r'<li class="row"><b>\1</b><span>\2</span></li>', h, flags=re.S)
        if faces:
            h = re.sub(r'(<li class="row"><b>)(<a href="\.\./char_v3/([^"/]+)\.html">)', lambda m: m.group(1) + m.group(2) + face(m.group(3), "../"), h)
        return re.sub(r'<ul>(\s*<li class="row">)', r'<ul class="rows">\1', h)

    def page(path, title, main, desc="", cls=""):
        up = base if path == "404.html" else "../" * path.count("/")   # the 404 page is shown at any depth
        robots = "" if indexable and path != "404.html" else '<meta name="robots" content="noindex">'
        canon = base + ("" if path == "index.html" else path)
        full = title if path == "index.html" else f"{title} · 明日方舟剧情 Wiki"
        def tab(k, name):
            here = path.startswith(k)
            return f'<a href="{up}{"char_index" if k == "char" else "story_index"}.html"{" class=here" if here else ""}>{name}</a>'
        t = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(full)}</title><meta name="description" content="{E(desc[:150])}">{robots}<link rel="canonical" href="{E(canon)}">
<meta name="theme-color" content="#0d0f10"><link rel="icon" href="{up}icon.svg" type="image/svg+xml"><link rel="stylesheet" href="{up}style.css?v={tag}"></head>
<body class="{cls}" data-up="{up}" data-v="{tag}" data-ext="{"" if clean_urls else ".html"}"><a class="skip" href="#main">跳到正文</a>
<header class="top"><a class="brand" href="{up}index.html">明日方舟剧情 Wiki</a><nav>{tab("char", "角色")}{tab("stor", "剧情")}</nav>
<div class="find" role="search"><input id="q" type="search" placeholder="搜索角色、别名、活动" aria-label="搜索角色、别名、活动" autocomplete="off"><ul id="hits" hidden></ul></div></header>
<main id="main">{main}</main>
<footer><div><p>制作：{"、".join(f'<a href="{E(url)}">{E(who)}</a>' for who, _, url in MAKERS)}</p>
<p>本站内容由大语言模型阅读剧情原文后总结生成，错误与幻觉无法完全避免，请勿当作一手来源。</p>
<p>玩家自制的非官方网站，与鹰角网络无关。《明日方舟》及其角色、剧情{"、图像" if faces else ""}的权利归鹰角网络所有。</p>
<p>数据来自 <a href="{GH}">littlepangding/arknights_lore_wiki</a>（<a href="{GH}/graphs/contributors">贡献者</a>，MIT License），版本 {COMMIT}，{DATE}。</p></div></footer>
<script src="{up}search.js?v={tag}" defer></script></body></html>"""
        f = out / path; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(t, encoding="utf-8")

    def latin(i):
        """The first alias in Latin letters (Amiya, Nearl): the operator's code name; "" when there is none."""
        t = chars[i]["title"]
        official = meta["chars"].get(i, {}).get("latin", "")
        if official and not t.isascii() and not re.search(r"[\u3000-\u9fff]", official):  # also Зима
            return official
        return "" if t.isascii() else next((a for a in chars[i]["alias"] if a.isascii() and re.search(r"[A-Za-z]{2}", a) and len(a) <= 24), "")

    def episode(i):
        m = re.fullmatch(r"main_(\d+)", i)
        return f"{int(m.group(1)):02d}" if m else ""

    def facts(i, up, full=False):
        """Class icon, stars and faction of an operator; nothing for anyone else."""
        m = meta["chars"].get(i)
        if not m:
            return ""
        icon = f'<img src="{up}class/{m["class"]}.webp" alt="" width="96" height="96">' if m["class"] in pics["class"] else ""
        job = f'<span class="job">{icon}{E(m["className"])}{"，" + E(m["sub"]) if full and m["sub"] else ""}</span>'
        camp = f'<span>{E(m["campName"])}</span>' if m["campName"] and m["camp"] != "none" else ""
        return f'<p class="facts">{job}<span class="stars" role="img" aria-label="{m["stars"]} 星">{"★" * m["stars"]}</span>{camp}</p>'

    def month(i):
        t = meta["stories"].get(i, {}).get("start", 0)
        return time.strftime("%Y.%m", time.gmtime(t + 8 * 3600)) if t else ""

    def names(ids, kind, up=""):
        pages = chars if kind == "char_v3" else stories
        pictured = kind == "char_v3" and any(i in faces for i in ids)
        def tile(i):
            sub = latin(i) if kind == "char_v3" else (f"EPISODE {episode(i)}" if episode(i) else "")
            m = meta["chars"].get(i) if kind == "char_v3" else None
            data = f' data-class="{m["class"]}" data-stars="{m["stars"]}"' if m else ""
            icon = f'<img class="cls" src="{up}class/{m["class"]}.webp" alt="{E(m["className"])}" width="96" height="96" loading="lazy">' if m and m["class"] in pics["class"] else ""
            return (f'<li{data}><a href="{up}{kind}/{i}.html">{face(i, up) if pictured else ""}<span class="n"><span>{E(pages[i]["title"])}</span>'
                    f'{f"<small lang=en>{E(sub)}</small>" if sub else ""}</span>{icon}</a></li>')
        return f'<ul class="names{" pics" if pictured else ""}">' + "".join(map(tile, ids)) + "</ul>"

    def gallery(ids):
        """Events with their title art, newest first; those without art follow as plain tiles."""
        art = sorted((i for i in ids if i in pics["event"]), key=lambda i: -meta["stories"].get(i, {}).get("start", 0))
        rest = [i for i in ids if i not in pics["event"]]
        cards = "".join(f'<li><a href="stories/{i}.html"><img src="event/{i}.webp" alt="" loading="lazy"><b>{E(stories[i]["title"])}</b>'
                        f'{f"<small lang=en>{month(i)}</small>" if month(i) else ""}</a></li>' for i in art)
        return (f'<ul class="events">{cards}</ul>' if art else "") + (names(rest, "stories") if rest else "")

    sec = dict(story_secs)
    main_line = sec.get("主线", [])
    section_of = {i: n for n, ids in story_secs for i in ids}
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    cards = {}
    for kind, pages in (("char_v3", chars), ("stories", stories)):
        for i, p in pages.items():
            body, toc = render(kind, p["body"], f"{kind}/{i}")
            body = rows(body)
            if kind == "stories" and cast.get(i):
                toc.append("登场角色"); body += f'<h2 id="s{len(toc)}">登场角色</h2>' + names(cast[i], "char_v3", "../")
            step = ""
            if kind == "stories" and i in main_line:
                n = main_line.index(i)
                near = [(main_line[n - 1], "上一章") if n else None, (main_line[n + 1], "下一章") if n + 1 < len(main_line) else None]
                step = '<nav class="step" aria-label="主线章节">' + "".join(
                    f'<a href="{x[0]}.html"><small>{x[1]}</small>{E(stories[x[0]]["title"])}</a>' if x else "<span></span>" for x in near) + "</nav>"
            plate = latin(i) if kind == "char_v3" else (f"EPISODE {episode(i)}" if episode(i) else "")
            others = [a for a in p.get("alias", []) if a != plate]
            alias = f'<p class="alias">{"".join(f"<span>{E(a)}</span>" for a in others)}</p>' if others else ""
            lead = p.get("lead") or plain(p["body"])[:150]
            m = meta["chars"].get(i) if kind == "char_v3" else None
            logo = f'<img class="camp" src="../camp/{m["camp"]}.webp" alt="" width="320" height="320">' if m and m["camp"] in pics["camp"] else ""
            art = f'<img class="art" src="../event/{i}.webp" alt="">' if kind == "stories" and i in pics["event"] else ""
            info = facts(i, "../", True) if kind == "char_v3" else f'<p class="facts"><span>{E(section_of[i])}</span>{f"<span>{month(i)}</span>" if month(i) else ""}</p>'
            # hover card: name, first lines, then what kind of page it is
            card = {"n": p["title"], "t": lead[:120] + ("…" if len(lead) > 120 else "")}
            if kind == "char_v3":
                if plate: card["l"] = plate
                if i in faces: card["f"] = 1
                if m: card.update(c=m["class"], cn=m["className"], s=m["stars"], g=m["campName"] if m["camp"] != "none" else "")
            else:
                card["k"] = section_of[i] + (f" {episode(i)}" if episode(i) else "")
                if month(i): card["d"] = month(i)
                if i in pics["event"]: card["e"] = 1
                who = sorted((c for c in cast.get(i, []) if c in faces), key=lambda c: -len(chars[c]["body"]))[:6]
                if who: card["w"] = who
            cards[f"{kind}/{i}"] = card
            tocs = "".join(f'<li><a href="#s{n}">{t}</a></li>' for n, t in enumerate(toc, 1))
            page(f"{kind}/{i}.html", p["title"],
                 f'<div class="plate{" pic" if kind == "char_v3" and i in faces else " ev" if art else ""}"><div>{logo}{face(i, "../") if kind == "char_v3" and i in faces else ""}{art}'
                 f'{f"<p class=code lang=en>{E(plate)}</p>" if plate else ""}<h1>{E(p["title"])}</h1>{info}{alias}</div></div>'
                 f'<div class="read"><aside><nav aria-label="本页目录"><ol>{tocs}</ol></nav></aside><article>{body}{step}'
                 f'<p class="tools"><a href="{GH}/issues/new?title={E(p["title"])}">报告错误</a><a href="{GH}/blob/main/docs/{kind}/{i}.md">查看源文件</a></p></article></div>', lead)

    def index(path, title, secs, kind):
        jump = "".join(f'<a href="#g{n}">{E(s)}<small>{len(ids)}</small></a>' for n, (s, ids) in enumerate(secs, 1))
        have = {m["class"]: m["className"] for m in meta["chars"].values()} if kind == "char_v3" else {}
        pick = ""
        if have and pics["class"]:                                 # shown by search.js: it needs a script to work
            pick = '<div class="pick" role="group" aria-label="按职业筛选" hidden>' + "".join(
                f'<button type="button" data-class="{c}" aria-pressed="false"><img src="class/{c}.webp" alt="" width="96" height="96">{E(have[c])}</button>' for c in CLASS_ORDER if c in have) + "</div>"
        parts = ""
        for n, (s, ids) in enumerate(secs, 1):
            bar = pick if any(i in meta["chars"] for i in ids) else ""
            parts += f'<section id="g{n}"><h2>{E(s)}</h2>{bar}{gallery(ids) if kind == "stories" and any(i in pics["event"] for i in ids) else names(ids, kind)}</section>'
        page(path, title, f'<div class="plate"><div><h1>{title}</h1><nav class="jump" aria-label="分类">{jump}</nav></div></div><div class="wide">{parts}</div>', title)
    index("char_index.html", "角色", char_secs, "char_v3"); index("story_index.html", "剧情", story_secs, "stories")

    line = "".join(f'<li><a href="stories/{i}.html"><i aria-hidden="true">{episode(i)}</i><b>{E(stories[i]["title"])}</b><small lang="en">EPISODE {episode(i)}</small></a></li>' for i in main_line)
    seen_in = collections.Counter(i for ids in cast.values() for i in ids)
    top = sorted(chars, key=lambda i: -seen_in[i])[:30]
    makers = "".join(f'<li><a href="{E(url)}"><b>{E(who)}</b><span>{E(video)}</span></a></li>' for who, video, url in MAKERS)
    # front page: (anchor, heading, content), and a side bar with those sections, the classes and the story types
    blocks = [("cast", "登场最多的角色", names(top, "char_v3") + f'<p class="more"><a href="char_index.html">全部 {len(chars)} 位角色</a></p>'),
              ("main-line", "主线", f'<div class="line"><ol tabindex="0" aria-label="主线章节，可左右滚动">{line}</ol></div>' if main_line else ""),
              ("side", "Side Story", gallery(sec["Side Story"]) if sec.get("Side Story") else ""),
              ("sets", "故事集", gallery(sec["故事集"]) if sec.get("故事集") else ""),
              ("makers", "制作", f'<ul class="makers">{makers}</ul>')]
    blocks = [b for b in blocks if b[2]]
    count = collections.Counter(m["class"] for i, m in meta["chars"].items() if i in chars)
    label = {m["class"]: m["className"] for m in meta["chars"].values()}
    side = '<p>本页</p><ul class="spy">' + "".join(f'<li><a href="#{k}">{E(h)}</a></li>' for k, h, _ in blocks) + "</ul>"
    side += "<p>角色</p><ul>" + "".join(
        f'<li><a href="char_index.html#class-{c}">{f'<img src="class/{c}.webp" alt="" width="96" height="96">' if c in pics["class"] else ""}{E(label[c])}<small>{count[c]}</small></a></li>' for c in CLASS_ORDER if count[c])
    side += "".join(f'<li><a href="char_index.html#g{n}">{E(h)}<small>{len(ids)}</small></a></li>' for n, (h, ids) in enumerate(char_secs, 1) if not (count and h == "干员")) + "</ul>"
    side += "<p>剧情</p><ul>" + "".join(f'<li><a href="story_index.html#g{n}">{E(h)}<small>{len(ids)}</small></a></li>' for n, (h, ids) in enumerate(story_secs, 1)) + "</ul>"
    page("index.html", "明日方舟剧情 Wiki", f"""<div class="hero"><div><h1>明日方舟<br>剧情 Wiki</h1>
<p>由大语言模型阅读剧情原文后整理的故事总结与角色经历。</p>
<div class="gates"><a href="char_index.html"><b>{len(chars)}</b>位角色</a><a href="story_index.html"><b>{len(stories)}</b>篇剧情</a></div></div></div>
<div class="front"><aside><nav aria-label="网站导航">{side}</nav></aside><div class="blocks">
{"".join(f'<section id="{k}"><h2>{E(h)}</h2>{body}</section>' for k, h, body in blocks)}</div></div>""",
         f"{len(stories)} 篇明日方舟剧情总结与 {len(chars)} 位角色的生平。", "home")
    (out / "cards.json").write_text(json.dumps(cards, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    idx = [[p["title"], "char_v3/" + i, 0, p["alias"]] + ([1] if i in faces else []) for i in order for p in [chars[i]]] + [[stories[i]["title"], "stories/" + i, 1, []] for _, ids in story_secs for i in ids]
    (out / "search.json").write_text(json.dumps(idx, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for f in ASSETS.iterdir():
        if f.suffix != ".json": shutil.copy(f, out / f.name)
    used = {"avatar": [i for i in chars if i in faces], "event": [i for i in stories if i in pics["event"]], "class": list(pics["class"]),
            "camp": sorted({m["camp"] for i, m in meta["chars"].items() if i in chars and m["camp"] in pics["camp"]})}
    for k, ids in used.items():
        if ids: (out / k).mkdir()
        for i in ids: shutil.copy(pics[k][i], out / k / f"{i}.webp")
    page("404.html", "没有这个页面", '<div class="wide"><h1>没有这个页面</h1><p>可以在上方搜索，或从<a href="' + base + 'index.html">首页</a>进入。</p></div>')
    if clean_urls:                                                # for hosts that serve X.html as X (Cloudflare Pages)
        own = re.compile(r'((?:href|content)=")((?:' + re.escape(base) + r")?(?:[\w./()'-]|%[0-9A-F]{2})*?)(index)?\.html(?=[\"#])")
        for f in out.rglob("*.html"):
            f.write_text(own.sub(lambda m: m.group(1) + ((m.group(2) or "./") if m.group(3) and m.group(2)[-1:] in ("", "/") else m.group(2) + (m.group(3) or "")), f.read_text(encoding="utf-8")), encoding="utf-8")
    if indexable:
        (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {base}sitemap.xml\n", encoding="utf-8")
        urls = [f.relative_to(out).as_posix() for f in sorted(out.rglob("*.html")) if f.name != "404.html"]
        if clean_urls:
            urls = [u if u == "index.html" else u[:-5] for u in urls]
        (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
            f"<url><loc>{E(base + ('' if u == 'index.html' else u))}</loc></url>" for u in urls) + "</urlset>", encoding="utf-8")
    missing = []
    for f in out.rglob("*.html"):
        for u in re.findall(r'(?:href|src)="([^"#]+)"', f.read_text(encoding="utf-8")):
            if not re.match(r"[a-z]+:", u) and not any((f.parent / (u.split("?")[0] + e)).resolve().exists() for e in ("", ".html")):
                missing.append(f"{f.relative_to(out)} -> {u}")
    return {"characters": len(chars), "portraits": len(used["avatar"]), "event_art": len(used["event"]), "stories": len(stories), "commit": COMMIT, "date": DATE, "missing": missing,
            "removed_links": bad, "notes": dict(problems), "sections": [(n, len(i)) for n, i in char_secs + story_secs]}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wiki-path", default="")
    ap.add_argument("--out", default="dist/website")
    ap.add_argument("--base-url", default=BASE_URL)
    ap.add_argument("--index", action="store_true", help="let search engines index the site and write sitemap.xml")
    ap.add_argument("--clean-urls", action="store_true", help="links without .html, for Cloudflare Pages")
    ap.add_argument("--assets", default=None, help="folder made by scripts.fetch_site_assets; without it the site is text only")
    args = ap.parse_args()
    report = build(args.wiki_path or bases.get_value("lore_wiki_path"), args.out, args.base_url, args.index, args.assets, args.clean_urls)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 1 if report["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())

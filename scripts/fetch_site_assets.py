"""Collect game pictures and facts for scripts.export_website (--assets): portraits, class icons, faction logos, event art.

    .venv/bin/python -m scripts.fetch_site_assets [--wiki-path ...] [--game-data-path ...] [--out tmp/site_assets]

Facts (class, stars, faction, event dates) come from ArknightsGameData; pictures from public asset repos (SOURCES).
All pictures are Arknights game assets and belong to Hypergryph; they are never committed here (tmp/ is gitignored).
Files that are already there are kept, so a later run fetches only what is new. Needs Pillow.

Story characters have no avatar in the game. `match_portraits` finds theirs in the story scripts: the picture that is on
screen (and in focus) while the character speaks, counted only in the stories the wiki page itself links. A picture is
used only if the character owns at least half of its lines, so generic faces and silhouettes stay out.

Corrections by hand go into website/portraits.json and always win: {"<char id>": "<picture name>"} uses that picture,
{"<char id>": null} uses none. --verify (optional, costs LLM calls) shows each new match to a vision model next to the
page's introduction; pictures it calls wrong are left out and listed for a human. Verdicts are kept in <out>/verify.json,
so a later run asks only about new matches.
"""
import argparse
import collections
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from libs.core import bases
from libs.core.llm_clients import add_llm_args, build_client_from_args

RAW = "https://raw.githubusercontent.com/"
SOURCES = {
    "avatar": RAW + "yuanyan3060/ArknightsGameResource/main/avatar/{}.png",
    "sprite": RAW + "akgcc/arkdata/main/assets/avg/characters/{}.png",
    "thumb": RAW + "akgcc/arkdata/main/thumbs/{}.webp",
    "coords": RAW + "akgcc/arkdata/main/cropper_data/avatar_coords.json",
    "class": RAW + "Aceship/Arknight-Images/main/classes/class_{}.png",
    "camp": RAW + "fexli/ArknightsResource/main/camplogo/logo_{}.png",
    "event": RAW + "ArknightsAssets/ArknightsAssets2/cn/assets/dyn/arts/ui/storyreview/hubs/{}.png",
}
CLASSES = {"PIONEER": ("vanguard", "先锋"), "WARRIOR": ("guard", "近卫"), "TANK": ("defender", "重装"), "SNIPER": ("sniper", "狙击"),
           "CASTER": ("caster", "术师"), "MEDIC": ("medic", "医疗"), "SUPPORT": ("supporter", "辅助"), "SPECIAL": ("specialist", "特种")}
CAMP_FILES = {"laterano": "Laterano", "leithanien": "Leithanien"}
FACE = 192
OVERRIDES = Path(__file__).resolve().parent.parent / "website" / "portraits.json"


def get(url):
    """Bytes of a public file, or None when it does not exist."""
    try:
        with urllib.request.urlopen(urllib.parse.quote(url, safe=":/"), timeout=90) as r:
            return r.read(20_000_000)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise


def save(data, target, size=None, box=None, quality=84):
    """Decode a PNG, crop to `box`, fit into `size`, write WebP. Returns False when there was no picture."""
    from PIL import Image

    if data is None:
        return False
    img = Image.open(io.BytesIO(data), formats=["PNG", "WEBP"]).convert("RGBA")
    if box:
        img = img.crop(box)
    if size:
        img.thumbnail(size, Image.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".part")
    img.save(part, "WEBP", quality=quality, method=6)
    part.replace(target)
    return True


def read_pages(docs):
    """char id -> (title, aliases, linked story ids)"""
    pages = {}
    for f in sorted((docs / "char_v3").glob("*.md")):
        t = f.read_text(encoding="utf-8")
        m = re.search(r"^## 其他名称\s*\n(.*?)(?=^## )", t, re.S | re.M)
        alias = [a.strip() for a in re.split("[;；\n]", m.group(1)) if a.strip()] if m else []
        pages[f.stem] = (re.search(r"^# (.+)$", t, re.M).group(1).strip(), alias, set(re.findall(r"\.\./stories/([^)]+)\.md", t)))
    return pages


def _args(text):
    return {k.lower(): v.strip('"') for k, v in re.findall(r'(\w+)\s*=\s*("[^"]*"|[^,)\s]+)', text)}


def speaker_pictures(lines):
    """Yield (speaker, picture, weight) for the spoken lines of one story script."""
    norm = lambda n: (n if "#" in n else n + "#1").lower() if n else ""
    slots, focus = {}, None
    for line in lines:
        n = re.match(r'\s*\[name\s*=\s*"([^"]*)"', line, re.I)
        if n:
            live = {k: v for k, v in slots.items() if v}
            only = next(iter(live)) if len(live) == 1 else None
            if only is not None and focus in (None, only):
                yield n.group(1).strip(), live[only], 2
            elif only is None and focus in live:
                yield n.group(1).strip(), live[focus], 3
            continue
        m = re.match(r"\s*\[(\w+)\s*(?:\((.*)\))?\s*\]", line)
        if not m:
            continue
        cmd, a = m.group(1).lower(), _args(m.group(2) or "")
        if cmd == "character":
            slots = {"1": norm(a.get("name", "")), "2": norm(a.get("name2", ""))}
            focus = a.get("focus") or (None if a.get("name2") else "1")
            if focus not in ("1", "2", None):
                focus = "-"
        elif cmd == "charslot":
            if not a.get("slot") and not a.get("name"):
                slots, focus = {}, None
                continue
            slot = a.get("slot", "m")
            if "name" in a:
                slots[slot] = norm(a["name"])
            elif "focus" not in a:
                slots.pop(slot, None)
            focus = a.get("focus", slot)
            if focus.lower() in ("n", "none"):
                focus = "-"


def match_portraits(pages, story_dir, review, known, min_lines=6, min_share=0.5):
    """story character id -> picture name (a key of `known`: lower-case name -> real name)."""
    base = lambda s: re.split(r"[#$]", s)[0]
    names = collections.defaultdict(set)
    for i, (title, alias, stories) in pages.items():
        for n in {title, *alias}:
            for e in stories:
                names[(e, n)].add(i)
    tally, owner = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    files = {str(f.relative_to(story_dir))[:-4].lower(): f for f in story_dir.rglob("*.txt")}
    for event, v in review.items():
        for d in v["infoUnlockDatas"]:
            f = files.get(d["storyTxt"].lower())
            if not f:
                continue
            for who, pic, weight in speaker_pictures(f.read_text(encoding="utf-8", errors="replace").splitlines()):
                ids = names.get((event, who), set())
                if len(ids) > 1:                                  # two pages share the name: only an exact title decides
                    titled = {i for i in ids if pages[i][0] == who}
                    ids = titled if len(titled) == 1 else set()
                key = next(iter(ids)) if ids else "name:" + who
                tally[key][pic] += weight
                owner[base(pic)][key] += weight
    found = {}
    for i in pages:
        if i.startswith("char_") or i not in tally:
            continue
        total, by_base = sum(tally[i].values()), collections.Counter()
        for s, v in tally[i].items():
            by_base[base(s)] += v
        for b, v in by_base.most_common(3):
            if v < min_lines or v / total < 0.3:
                break
            if v / sum(owner[b].values()) < min_share:
                continue
            options = [c for s, _ in tally[i].most_common() if base(s) == b for c in (s, s + "$1", s.split("$")[0])]
            options += [b + "#1$1", b + "#1", b]
            hit = next((known[c] for c in options if c in known), None)
            if hit:
                found[i] = hit
                break
    return found


VERIFY_SYSTEM = "你是《明日方舟》剧情 wiki 的图片核对员。只根据图片里看得见的特征和给出的文字判断，不要猜。"
VERIFY_PROMPT = """图片是一张编号的头像拼图。这些头像是程序按剧情脚本自动配给角色的，可能配错人。
请逐个核对头像与文字介绍是否矛盾：性别、大致年龄、是人还是动物或机械、文字明确写到的外貌。
- wrong：看得见的特征与文字明确矛盾，或头像是空白、纯黑剪影、损坏的图。
- ok：没有矛盾，且有特征相符。
- unsure：文字没有可核对的信息。拿不准就写 unsure。
《明日方舟》的角色多为有兽耳、角、尾巴或翅膀的人形种族，也有企鹅、猫、狼等动物外形的角色；头像看不到全身，看不到的特征不算矛盾。
每个编号只输出一行，格式为：编号|ok 或 wrong 或 unsure|理由（不超过 20 字）。不要输出其他内容。

{people}
"""
BATCH = 12


def contact_sheet(files, target):
    from PIL import Image, ImageDraw, ImageFont

    cell, font = 208, ImageFont.load_default(28)
    sheet = Image.new("RGB", (cell * 4, (cell + 36) * -(-len(files) // 4)), (70, 80, 86))
    draw = ImageDraw.Draw(sheet)
    for n, f in enumerate(files):
        x, y = n % 4 * cell, n // 4 * (cell + 36)
        img = Image.open(f).convert("RGBA").resize((cell - 8, cell - 8))
        sheet.paste(img, (x + 4, y + 36), img)
        draw.text((x + 6, y + 2), str(n + 1), font=font, fill="white")
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, "PNG")


def parse_verdicts(answer, count):
    """number -> (verdict, why); raises ValueError unless every picture got a usable verdict."""
    rows = re.findall(r"^[^\w\n]*(\d+)[ \t]*[|｜][ \t]*(ok|wrong|unsure)\b[ \t]*(?:[|｜][ \t]*(.*))?$", answer, re.M | re.I)
    got = {int(n): (v.lower(), (why or "").strip()[:80]) for n, v, why in rows}
    if set(got) != set(range(1, count + 1)):
        raise ValueError(f"verdicts for {sorted(got)} instead of 1-{count}")
    return got


def ask_about_picture(client, backend, prompt, image):
    image = Path(image).resolve()
    if backend == "claude":                                       # may read that one folder, nothing else
        client.extra_args = ["--add-dir", str(image.parent), "--allowedTools", "Read"]
        return client.query(VERIFY_SYSTEM, f"先用 Read 工具打开图片 {image}\n\n{prompt}")
    if backend == "gai":
        from PIL import Image

        return client.gai_client.models.generate_content(model=client.default_model, contents=[VERIFY_SYSTEM + prompt, Image.open(image)]).text or ""
    return client.query(VERIFY_SYSTEM, f"@{image}\n\n{prompt}")


def verify(npc, docs, out, args):
    """Ask about matches without a verdict; returns all verdicts {char id: {pic, verdict, why}}."""
    record = out / "verify.json"
    done = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    todo = [i for i in sorted(npc) if done.get(i, {}).get("pic") != npc[i] and (out / f"avatar/{i}.webp").exists()]
    if args.verify_limit:
        todo = todo[: args.verify_limit]
    client, backend = build_client_from_args(args) if todo else (None, "")

    def ask(batch):
        people = []
        for n, i in enumerate(batch, 1):
            t = (docs / "char_v3" / f"{i}.md").read_text(encoding="utf-8")
            m = re.search(r"^## 简要介绍\s*\n(.*?)(?=^## )", t, re.S | re.M)
            intro = re.sub(r"\s+", " ", m.group(1))[:260] if m else "（无介绍）"
            people.append(f"{n}. {re.search(r'^# (.+)$', t, re.M).group(1)}：{intro}")
        sheet = out / "verify" / f"{batch[0]}_{len(batch)}.png"
        contact_sheet([out / f"avatar/{i}.webp" for i in batch], sheet)
        return parse_verdicts(ask_about_picture(client, backend, VERIFY_PROMPT.format(people="\n".join(people)), sheet), len(batch))

    for at in range(0, len(todo), BATCH):
        batch = todo[at : at + BATCH]
        try:
            got = ask(batch)
            for n, i in enumerate(batch, 1):                      # "wrong" needs a second look at the picture alone
                if got[n][0] == "wrong":
                    again = ask([i])[1]
                    got[n] = again if again[0] == "wrong" else ("unsure", f"第一次判错：{got[n][1]}；复查：{again[1]}")
        except ValueError as err:                                 # not checked is not the same as fine: say so, ask again next time
            print(f"WARN: no usable answer for {batch[0]} .. {batch[-1]}: {err}")
            continue
        for n, i in enumerate(batch, 1):
            done[i] = {"pic": npc[i], "verdict": got[n][0], "why": got[n][1]}
        record.write_text(json.dumps(done, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        print(f"verified {min(at + BATCH, len(todo))} of {len(todo)}")
    return done


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wiki-path", default="")
    ap.add_argument("--game-data-path", default="")
    ap.add_argument("--out", default="tmp/site_assets")
    ap.add_argument("--verify", action="store_true", help="let a vision model check new story-character matches (LLM cost)")
    ap.add_argument("--verify-limit", type=int, default=0, help="check at most this many matches (0 = all new ones)")
    add_llm_args(ap)
    args = ap.parse_args()
    docs = Path(args.wiki_path or bases.get_value("lore_wiki_path")) / "docs"
    data = Path(args.game_data_path or bases.get_value("game_data_path")) / "zh_CN" / "gamedata"
    table = lambda n: json.loads((data / "excel" / f"{n}.json").read_text(encoding="utf-8"))
    chars, teams, review, subs = table("character_table"), table("handbook_team_table"), table("story_review_table"), table("uniequip_table")["subProfDict"]
    pages, out, jobs, meta = read_pages(docs), Path(args.out), [], {"chars": {}, "stories": {}}

    camps = set()
    for i in pages:
        c = chars.get(i)
        if not c or c["profession"] not in CLASSES:
            continue
        power = c.get("mainPower") or c
        camp = power.get("teamId") or power.get("groupId") or power.get("nationId") or ""
        camps.add(camp)
        meta["chars"][i] = {"class": CLASSES[c["profession"]][0], "className": CLASSES[c["profession"]][1],
                            "sub": subs.get(c["subProfessionId"], {}).get("subProfessionName", ""), "stars": int(str(c["rarity"]).split("_")[-1]),
                            "latin": (c.get("appellation") or "").strip(), "camp": camp, "campName": teams.get(camp, {}).get("powerName", "")}
        jobs.append((out / f"avatar/{i}.webp", SOURCES["avatar"].format(i), (FACE, FACE), None))
    for key, _ in CLASSES.values():
        jobs.append((out / f"class/{key}.webp", SOURCES["class"].format(key), (96, 96), None))
    for camp in camps - {"", "none"}:
        jobs.append((out / f"camp/{camp}.webp", SOURCES["camp"].format(CAMP_FILES.get(camp, camp)), (320, 320), None))
    for e, v in review.items():
        meta["stories"][e] = {"start": v["startTime"] if v["startTime"] > 0 else 0}
        if v.get("storyEntryPicId"):
            hub = "activity" if v["entryType"] == "ACTIVITY" else "mini/storyentrypic"
            jobs.append((out / f"event/{e}.webp", SOURCES["event"].format(f"{hub}/{v['storyEntryPicId'].lower()}"), (900, 900), None))

    coords = json.loads(get(SOURCES["coords"]))
    known = {k.lower(): k for k in coords}
    npc = match_portraits(pages, data / "story", review, known)
    fixed = json.loads(OVERRIDES.read_text(encoding="utf-8")) if OVERRIDES.exists() else {}
    for i, pic in fixed.items():
        if pic is None:
            npc.pop(i, None)
        elif pic.lower() in known:
            npc[i] = known[pic.lower()]
        else:
            raise SystemExit(f"{OVERRIDES.name}: no picture called {pic!r} (for {i})")
    for i, pic in npc.items():
        c = coords[pic]                                           # a 96 px window over the picture scaled by s
        left, top, side = -c["x"] / c["s"], -c["y"] / c["s"], 96 / c["s"]
        jobs.append((out / f"avatar/{i}.webp", SOURCES["sprite"].format(pic.lower()), (FACE, FACE), tuple(round(x) for x in (left, top, left + side, top + side))))
    record = out / "npc.json"                                     # a changed match replaces the old picture
    before = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    for i, pic in before.items():
        if npc.get(i) != pic:
            (out / f"avatar/{i}.webp").unlink(missing_ok=True)

    def run(job):
        target, url, size, box = job
        if target.exists():
            return "kept"
        if save(get(url), target, size, box):
            return "fetched"
        pic = npc.get(target.stem) if box else None                # no full picture: the repo's own 96 px crop
        if pic and save(get(SOURCES["thumb"].format(pic.lower())), target):
            return "fetched"
        return f"missing {target.parent.name}/{target.stem}"
    with ThreadPoolExecutor(8) as pool:
        got = collections.Counter(pool.map(run, jobs))
    out.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(npc, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    verdicts = verify(npc, docs, out, args) if args.verify else json.loads((out / "verify.json").read_text(encoding="utf-8")) if (out / "verify.json").exists() else {}
    wrong = [i for i, v in verdicts.items() if v["verdict"] == "wrong" and npc.get(i) == v["pic"] and i not in fixed]
    meta["rejected"] = sorted(wrong)                              # export_website leaves these portraits out
    for i in meta["rejected"]:
        print(f"left out: {i} {pages[i][0]} ({verdicts[i]['pic']}): {verdicts[i]['why']}")
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"operators {len(meta['chars'])}, story characters with a picture {len(npc)} of {sum(not i.startswith('char_') for i in pages)}")
    print(dict(got))


if __name__ == "__main__":
    sys.exit(main())

"""Post-process the wiki data after the LLM steps and before compile_website. No LLM, no game data; safe to run again.

    .venv/bin/python -m scripts.postprocess_wiki [--wiki-path ...] [--check]

- Replaces leftover script placeholders ({@nickname} -> 博士, {@nbs} -> space) in data/char_v3, data/stories, data/chars
  and data/provenance. Cached prompts (prompt_*.txt) are left alone.
- Writes data/story_refs.json: which story each source note （出自 …） and 《story》 mention points to (libs/story_refs.py).
  compile_website turns these into links.
--check changes nothing and exits 1 when something would change.
"""
import argparse
import json
import sys
from pathlib import Path

from libs.core import bases
from libs.story_refs import REFS_FILE, clean_placeholders, find_refs, page_files, story_titles


def run(data, check=False):
    data = Path(data)
    changed, refs, lost = [], {}, []

    def put(path, old, new):
        if new != old:
            changed.append(str(path.relative_to(data)))
            if not check:
                path.write_text(new, encoding="utf-8")

    titles = story_titles(data)
    for sub in ("char_v3", "stories", "chars"):
        for f in page_files(data, sub):
            old = f.read_text(encoding="utf-8")
            text = clean_placeholders(old)
            put(f, old, text)
            if sub != "chars":
                found, missing = find_refs(text, titles, own=f.stem if sub == "stories" else "", char=f.stem if sub == "char_v3" else "")
                if found:
                    refs[f"{sub}/{f.stem}"] = found
                lost += [(f"{sub}/{f.stem}", m) for m in missing]
    for f in sorted((data / "provenance").rglob("*.json")):
        old = f.read_text(encoding="utf-8")
        if "{@" in old:
            new = clean_placeholders(old)
            json.loads(new)
            put(f, old, new)
    path = data / REFS_FILE
    put(path, path.read_text(encoding="utf-8") if path.exists() else "", json.dumps(refs, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return changed, refs, lost


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wiki-path", default="")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--show-unlinked", action="store_true", help="list the source notes that name no known story")
    args = ap.parse_args()
    changed, refs, lost = run(Path(args.wiki_path or bases.get_value("lore_wiki_path")) / "data", args.check)
    print(f"{'would change' if args.check else 'changed'} {len(changed)} files; {sum(map(len, refs.values()))} story titles linked on {len(refs)} pages; {len(lost)} source notes without a story")
    for page, note in lost if args.show_unlinked else []:
        print(page, note)
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())

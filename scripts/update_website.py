"""Rebuild the website from the wiki data in one command. No LLM unless --verify is given; safe to run again.

    .venv/bin/python -m scripts.update_website [--wiki-path ...] [--game-data-path ...] [--out dist/website] [--index] [--verify]

1. scripts.postprocess_wiki    placeholders in data/, data/story_refs.json
2. scripts.compile_website     data/ -> docs/*.md (GitHub Pages)
3. scripts.fetch_site_assets   portraits, icons, event art (only what is new); --verify checks new portraits with an LLM
4. scripts.export_website      docs/ -> the static website

Steps 1 and 2 change the wiki repo's data/ and docs/: review and commit them there. Nothing is pushed or published.
"""
import argparse
import subprocess
import sys

from libs.core import bases
from libs.core.llm_clients import add_llm_args


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wiki-path", default="")
    ap.add_argument("--game-data-path", default="")
    ap.add_argument("--assets", default="tmp/site_assets")
    ap.add_argument("--no-assets", action="store_true", help="text-only website, no downloads")
    ap.add_argument("--out", default="dist/website")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--clean-urls", action="store_true", help="links without .html, for Cloudflare Pages")
    ap.add_argument("--index", action="store_true", help="let search engines in and write sitemap.xml")
    ap.add_argument("--verify", action="store_true", help="let a vision model check new portraits (LLM cost)")
    add_llm_args(ap)
    a = ap.parse_args()
    wiki = ["--wiki-path", a.wiki_path or bases.get_value("lore_wiki_path")]
    game = ["--game-data-path", a.game_data_path or bases.get_value("game_data_path")]
    steps = [("postprocess_wiki", wiki), ("compile_website", wiki + game)]
    if not a.no_assets:
        llm = ["--verify"] + (["--llm", a.llm] if a.llm else []) + (["--model", a.model] if a.model else []) if a.verify else []
        steps.append(("fetch_site_assets", wiki + game + ["--out", a.assets] + llm))
    steps.append(("export_website", wiki + ["--out", a.out] + ([] if a.no_assets else ["--assets", a.assets])
                  + (["--base-url", a.base_url] if a.base_url else []) + (["--index"] if a.index else []) + (["--clean-urls"] if a.clean_urls else [])))
    for name, extra in steps:
        print(f"== {name}", flush=True)
        if subprocess.run([sys.executable, "-m", f"scripts.{name}", *extra]).returncode:
            print(f"stopped: {name} failed")
            return 1
    print(f"done: {a.out}/index.html")


if __name__ == "__main__":
    sys.exit(main())

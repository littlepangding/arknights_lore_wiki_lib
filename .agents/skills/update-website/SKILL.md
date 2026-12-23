---
name: update-website
description: Rebuild the Arknights lore wiki website after the wiki data changed. TRIGGER when the user says "update the website", "rebuild the site", "export the wiki", asks to fix a wrong portrait or story link on the site, or right after update-lore-wiki step 5. Post-processes data (placeholders, story links), compiles docs, fetches pictures, exports the static site. No LLM unless the user asks for the portrait check.
---

# Update the website

Run from `arknights_lore_wiki_lib/`. Paths come from `keys.json` (`lore_wiki_path`, `game_data_path`) or `--wiki-path` / `--game-data-path`. On a fresh checkout: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.

## Steps

1. Pull `ArknightsGameData` and the wiki repo; make sure the wiki repo is clean and on a working branch, not `main`.
2. `.venv/bin/python -m scripts.update_website`
3. Check the output:
   - `missing` must be `[]` and `removed_links` should be `[]`: each entry is a link to a page that does not exist.
   - "source notes without a story": `scripts.postprocess_wiki --check --show-unlinked` lists them. Voice lines and archives are normal; a story title there means a new citation format, to be taught to `_candidates` in `libs/story_refs.py` (with a test).
   - `missing event/...` or `missing avatar/...`: the asset repos do not have that picture yet. The site works without it.
4. Look at the result: `python3 -m http.server -d dist/website`. Open the home page, a new story, a new character, and hover a few links.
5. Review the wiki repo's diff. `data/` should change only in placeholders and `story_refs.json`; `docs/` only in links and new content. Commit both together with the content update, on a branch, and open a PR. Ask the user before pushing.

`update_website` never pushes or publishes. The live site is https://arknightswiki.com/ (Cloudflare Pages, project `arknightswiki`); build for it with `--index --clean-urls`. Uploading needs the owner's Cloudflare token and is a separate step the user must ask for.

## Portraits

- Operators use their avatar. Story characters use the picture on screen while they speak, counted only in stories their page links (`match_portraits`).
- Wrong or missing portrait: put the picture name in `website/portraits.json` (names: `akgcc/arkdata`, `thumbs/`, without `.webp`), or `null` for none, then run step 2 again. Overrides always win.
- Optional check: `scripts.update_website --verify --llm claude --model <vision model>`. **It costs LLM calls (one per 12 new portraits), so ask the user first.** Pictures judged wrong twice are left out and printed; verdicts stay in `tmp/site_assets/verify.json`.

## Rules

- Never commit pictures: they belong to Hypergryph. `tmp/` and `dist/` are gitignored.
- Never edit `docs/` or the exported site by hand; fix `data/` or the scripts.
- Keep it backward compatible: `compile_website` without `data/story_refs.json` must render as before (there is a test).

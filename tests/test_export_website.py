import json
import subprocess

import pytest

from scripts.export_website import build

WARN = "| :warning: 注意 |\n|:--|\n| 说明 |\n\n"


@pytest.fixture
def wiki(tmp_path):
    w = tmp_path / "wiki"
    for d in ("char_v3", "chars", "stories"):
        (w / "docs" / d).mkdir(parents=True)
    d = w / "docs"
    (d / "char_v3/char_1.md").write_text(
        f"# 甲\n页面版本:v4\n\n{WARN}## 其他名称\nA;阿甲\n## 简要介绍\n甲的介绍。\n## 相关角色\n"
        "-   **[乙](char_2.md)([v1](../chars/char_2.md))**：朋友\n-   **[无](gone.md)**：没有页面\n"
        "## 相关活动\n-   **[故事](../stories/main_2.md)**：出场\n", encoding="utf-8")
    (d / "char_v3/char_2.md").write_text(f"# 乙\n\n{WARN}## 其他名称\n\n## 简要介绍\n<script>alert(1)</script>\n", encoding="utf-8")
    for n in (10, 2):
        (d / f"stories/main_{n}.md").write_text(f"# 故事{n}\n\n{WARN}## 剧情总结\n正文\n", encoding="utf-8")
    (d / "char_index.md").write_text("## 干员 (共计:2)\n| [甲](char_v3/char_1.md)([v1](chars/char_1.md)) | [乙](char_v3/char_2.md) |\n", encoding="utf-8")
    (d / "story_index.md").write_text("## 主线 (共计:2)\n| [故事10](stories/main_10.md) | [故事2](stories/main_2.md) |\n", encoding="utf-8")
    git = ["git", "-C", str(w), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    for a in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run(git + a, check=True)
    return w


def test_export(wiki, tmp_path):
    out = tmp_path / "site"
    r = build(wiki, out)
    assert (r["characters"], r["stories"], r["missing"]) == (2, 2, [])
    assert r["removed_links"] == ["char_v3/char_1 -> gone.md"]
    page = (out / "char_v3/char_1.html").read_text(encoding="utf-8")
    assert "../char_v3/char_2.html" in page and "../stories/main_2.html" in page
    assert "[v1]" not in page and "gone" not in page and "noindex" in page
    assert "<script>alert" not in (out / "char_v3/char_2.html").read_text(encoding="utf-8")
    assert "../char_v3/char_1.html" in (out / "stories/main_2.html").read_text(encoding="utf-8")
    idx = (out / "story_index.html").read_text(encoding="utf-8")
    assert idx.index("main_2.html") < idx.index("main_10.html")
    assert ["甲", "char_v3/char_1", 0, ["A", "阿甲"]] in json.loads((out / "search.json").read_text(encoding="utf-8"))


def test_indexable_and_refuses_foreign_folder(wiki, tmp_path):
    out = tmp_path / "site"
    build(wiki, out, "https://example.com/w", indexable=True)
    assert "https://example.com/w/stories/main_2.html" in (out / "sitemap.xml").read_text(encoding="utf-8")
    assert "noindex" not in (out / "index.html").read_text(encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("x")
    with pytest.raises(SystemExit):
        build(wiki, other)
    assert (other / "keep.txt").exists()


def test_assets_are_optional(wiki, tmp_path):
    assets = tmp_path / "assets"
    for name in ("avatar/char_1", "avatar/char_9", "class/caster", "camp/rhodes", "event/main_2"):
        f = assets / f"{name}.webp"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    fact = {"class": "caster", "className": "术师", "sub": "中坚术师", "stars": 5, "camp": "rhodes", "campName": "罗德岛"}
    (assets / "meta.json").write_text(json.dumps({"chars": {"char_1": fact}, "stories": {"main_2": {"start": 1761951600}}}), encoding="utf-8")
    out = tmp_path / "site"
    r = build(wiki, out, assets=assets)
    assert (r["portraits"], r["event_art"], r["missing"]) == (1, 1, [])
    assert [f.name for f in (out / "avatar").iterdir()] == ["char_1.webp"]
    page = (out / "char_v3/char_1.html").read_text(encoding="utf-8")
    assert "术师，中坚术师" in page and "★★★★★" in page and "罗德岛" in page
    cards = json.loads((out / "cards.json").read_text(encoding="utf-8"))
    assert cards["char_v3/char_1"]["t"] == "甲的介绍。" and cards["stories/main_2"]["w"] == ["char_1"]
    r = build(wiki, out)
    assert r["portraits"] == 0 and not (out / "avatar").exists() and "cards.json" in {f.name for f in out.iterdir()}


def test_version_tag_is_stable(wiki, tmp_path):
    pages = []
    for name in ("a", "b"):
        build(wiki, tmp_path / name)
        pages.append((tmp_path / name / "index.html").read_text(encoding="utf-8"))
    assert pages[0] == pages[1] and "style.css?v=" in pages[0]


def test_front_page_side_bar(wiki, tmp_path):
    build(wiki, tmp_path / "site")
    text = (tmp_path / "site/index.html").read_text(encoding="utf-8")
    side = text[text.index("<aside>") : text.index("</aside>")]
    assert 'href="#main-line"' in side and 'href="story_index.html#g1"' in side and 'href="char_index.html#g1"' in side
    assert 'href="#side"' not in side  # no such section in this wiki


def test_clean_urls(wiki, tmp_path):
    out = tmp_path / "site"
    r = build(wiki, out, "https://example.com", indexable=True, clean_urls=True)
    assert r["missing"] == []
    page, home, lost = ((out / f).read_text(encoding="utf-8") for f in ("char_v3/char_1.html", "index.html", "404.html"))
    assert 'href="../stories/main_2"' in page and 'href="../"' in page and "canonical\" href=\"https://example.com/char_v3/char_1\"" in page
    assert 'href="char_index"' in home and 'href="./"' in home and not any('.html"' in x or ".html#" in x for x in (page, home, lost))
    assert 'href="https://example.com/"' in lost and "noindex" in lost and "noindex" not in home
    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    assert "https://example.com/stories/main_2<" in sitemap and "404" not in sitemap and ".html" not in sitemap
    assert "Sitemap: https://example.com/sitemap.xml" in (out / "robots.txt").read_text(encoding="utf-8")


def test_makers_are_credited(wiki, tmp_path):
    build(wiki, tmp_path / "site")
    for f in ("index.html", "char_v3/char_1.html"):
        text = (tmp_path / "site" / f).read_text(encoding="utf-8")
        assert "BV1gdJ7zqESe" in text and "BV1ypCXzJEHw" in text

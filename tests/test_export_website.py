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

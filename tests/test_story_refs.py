import json

from libs.story_refs import clean_placeholders, find_refs, link_stories
from libs.ui import get_char_md_page, get_char_name_from_story
from libs.core.bases import char_wiki_tags
from scripts.fetch_site_assets import match_portraits, parse_verdicts, speaker_pictures
from scripts.postprocess_wiki import run

TITLES = {"慈悲灯塔": {"main_14"}, "起点": {"story_nearl2_set_1", "story_gnosis_set_1"}, "画中人": {"act16d5"}, "长夜临光": {"act13side"}}


def test_placeholders():
    assert clean_placeholders("“再见，Dr.{@nickname}。”{@Nickname}博士，Ave{@nbs}Mujica") == "“再见，博士。”博士，Ave Mujica"
    assert clean_placeholders("博士") == "博士"


def test_find_refs():
    text = "<相关活动>\n- 起点：x\n- 长夜临光：y\n</相关活动>《长夜临光》《画中人》（出自 主线《慈悲灯塔》）（出自 画中人·拙山）（出自 干员语音·交谈2）"
    refs, lost = find_refs(text, TITLES, char="char_1014_nearl2")
    assert refs == {"慈悲灯塔": "main_14", "画中人": "act16d5", "起点": "story_nearl2_set_1", "长夜临光": "act13side"}
    assert lost == ["（出自 干员语音·交谈2）"]
    refs, _ = find_refs("《画中人》（出自 干员密录/起点）", TITLES, char="extended_char_x")
    assert refs == {}  # not listed on the page; a title two stories share


def test_link_stories():
    refs = {"慈悲灯塔": "main_14"}
    once = link_stories("在《慈悲灯塔》中。（出自 慈悲灯塔 / 终幕）慈悲灯塔", refs)
    assert once == "在《[慈悲灯塔](../stories/main_14.md)》中。（出自 [慈悲灯塔](../stories/main_14.md) / 终幕）慈悲灯塔"
    assert link_stories(once, refs) == once
    assert link_stories("《慈悲灯塔》", {}) == "《慈悲灯塔》"


def _page(path, extra=""):
    body = {t: "x" for t in char_wiki_tags}
    body.update({"ID": "char_1", "名称": "甲", "剧情高光": "- 台词（出自 慈悲灯塔）" + extra})
    path.write_text("\n".join(f"<{k}>\n{v}\n</{k}>" for k, v in body.items()), encoding="utf-8")


def test_postprocess_is_idempotent_and_compile_without_refs_is_unchanged(tmp_path):
    data = tmp_path / "data"
    for d in ("char_v3", "stories", "chars", "provenance"):
        (data / d).mkdir(parents=True)
    _page(data / "char_v3/char_1.txt", " {@nickname}")
    (data / "char_v3/prompt_char_1.txt").write_text("{@nickname}", encoding="utf-8")
    (data / "stories/main_14.txt").write_text("<活动名称>慈悲灯塔</活动名称>", encoding="utf-8")
    assert run(data, check=True)[0] == ["char_v3/char_1.txt", "story_refs.json"]
    assert not (data / "story_refs.json").exists()
    run(data)
    assert run(data)[0] == []
    assert (data / "char_v3/prompt_char_1.txt").read_text(encoding="utf-8") == "{@nickname}"
    refs = json.loads((data / "story_refs.json").read_text(encoding="utf-8"))
    assert refs == {"char_v3/char_1": {"慈悲灯塔": "main_14"}}
    plain, linked = (get_char_md_page(str(data / "char_v3/char_1.txt"), story_refs=r)[2] for r in (None, refs))
    assert "（出自 慈悲灯塔）" in plain and "](" not in plain.split("## 剧情高光")[1]
    assert "（出自 [慈悲灯塔](../stories/main_14.md)）" in linked


def test_portraits_follow_the_speaker(tmp_path):
    script = ['[Character(name="avg_npc_1#1$1",name2="avg_npc_2#1$1",focus=1)]', '[name="甲"]x', '[Character(name="avg_npc_1#1$1",name2="avg_npc_2#1$1",focus=2)]',
              '[name="乙"]x', "[Character]", '[name="甲"]旁白', '[charslot(slot="m",name="avg_npc_3",focus="m")]', '[name="丙"]x', '[name="路人"]x', '[name="路人"]x']
    assert [(w, p) for w, p, _ in speaker_pictures(script)][:3] == [("甲", "avg_npc_1#1$1"), ("乙", "avg_npc_2#1$1"), ("丙", "avg_npc_3#1")]
    (tmp_path / "a.txt").write_text("\n".join(script * 3), encoding="utf-8")
    pages = {"extended_char_a": ("甲", [], {"ev"}), "extended_char_c": ("丙", [], {"ev"}), "extended_char_z": ("乙", [], {"other"})}
    review = {"ev": {"infoUnlockDatas": [{"storyTxt": "a"}]}}
    known = {f"avg_npc_{n}#1$1": f"avg_npc_{n}#1$1" for n in (1, 2, 3)}
    # 丙 shares a generic picture with 路人, 乙's page does not list this story
    assert match_portraits(pages, tmp_path, review, known) == {"extended_char_a": "avg_npc_1#1$1"}


def test_verdicts_must_cover_every_picture():
    assert parse_verdicts("好的\n1|ok|\n2 | wrong | 性别“不符”", 2) == {1: ("ok", ""), 2: ("wrong", "性别“不符”")}
    for bad in ("", "1|ok|x", "1|maybe|x\n2|ok|x"):
        try:
            parse_verdicts(bad, 2)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_records_sharing_a_title_keep_their_own_operator():
    owners = {"起点": "灵知", "story_gnosis_set_1": "灵知", "story_nearl2_set_1": "耀骑士临光"}
    assert get_char_name_from_story("起点", owners, "story_nearl2_set_1") == "(耀骑士临光)"
    assert get_char_name_from_story("起点", owners) == "(灵知)"  # as before for callers without an id

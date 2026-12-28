"""F8 和导入使用同一帧定位卡片。只提供模拟 OCR 原文，不访问桌面、网络或玩家缓存。"""

from threading import Event
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from hextech_aram.config import (
    DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_OCR_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS,
    DEFAULT_OCR_REGIONS, AppSettings,
)
from hextech_aram.data.repository import DataRepository
from hextech_aram.ocr import AugmentMatcher, OcrLine
from hextech_aram.ocr.winrt_ocr import region_boxes
from hextech_aram.ui import tasks


CENTERS = (.185, .395, .605, .815)
TIGHT = (.223, .408, .592, .777)
NAMES = ("快步", "珠光护手", "虚幻武器", "暴击律动")


@pytest.fixture(scope="module")
def repo():
    return DataRepository(offline=True)


def _lines(centers, names):
    return [OcrLine(name, cx * 1920 - 134 - 40, 87, 80, 20)
            for cx, name in zip(centers, names, strict=True) if name]


def test_crop_bounds_and_legacy_calibration():
    assert tuple(AppSettings().ocr_regions) == DEFAULT_OCR_REGIONS
    assert tuple(AppSettings().card_title_regions) == DEFAULT_CARD_TITLE_REGIONS
    assert len(region_boxes((1920, 1080), DEFAULT_OCR_REGIONS)) == 3
    for regions, top, height in ((DEFAULT_FOUR_CARD_OCR_REGIONS, 167, 471),
                                 (DEFAULT_FOUR_CARD_TITLE_REGIONS, 355, 85)):
        boxes = region_boxes((1000, 1000), regions)
        assert boxes == [(int(x * 1000) - 83, top, int(x * 1000) + 83, top + height) for x in CENTERS]
    for n in (0, 1, 2, 5):
        with pytest.raises(ValueError, match="三个或四个"):
            region_boxes((1000, 1000), [DEFAULT_OCR_REGIONS[0]] * n)
    with pytest.raises(ValueError, match="超出屏幕"):
        region_boxes((1000, 1000), (*DEFAULT_OCR_REGIONS, (.9, .2, .2, .1)))


@pytest.mark.parametrize("imported", [False, True])
@pytest.mark.parametrize("width,centers", [(1920, CENTERS), (2560, TIGHT)])
def test_four_card_full_reads_follow_layout_and_survive_rematch(
        repo, tmp_path, monkeypatch, imported, width, centers):
    # 每张卡的中心画一个小标记。裁到三卡中心或漏加、重复加超宽屏偏移都读不到标记。
    frame = Image.new("L", (width, 1080))
    draw = ImageDraw.Draw(frame)
    for x in centers:
        cx = (width - 1920) // 2 + round(x * 1920)
        draw.rectangle((cx - 7, 429, cx + 7, 441), fill=255)
    path = tmp_path / "四选一.png" if imported else None
    if imported:
        frame.save(path)
    grab, captured, engine = Mock(return_value=frame), Mock(), Mock()
    monkeypatch.setattr(tasks, "capture_screen", grab)
    unknown = "蘑菇快递员"
    engine.recognize_lines.return_value = _lines(centers, ("快步（E）", *NAMES[1:3], unknown))
    engine.recognize_cards_fast.return_value = [""]
    # 说明中的其他卡名即使在整卡里得分更高，也不能取代已定位的技能标题。
    engine.recognize_image.side_effect = ["快步（E）\n获得魔法飞弹的效果", "", "", NAMES[3]]
    result = tasks.recognize_cards(engine, repo.snapshot.matcher, DEFAULT_OCR_REGIONS, path, Event(), captured)
    assert tuple(m.name for m in result) == NAMES and all(not m.low_confidence for m in result)
    assert grab.call_count == captured.call_count == int(not imported)
    engine.recognize_lines.assert_called_once()
    engine.recognize_cards_fast.assert_called_once()
    assert engine.recognize_image.call_count == 4
    for call in engine.recognize_image.call_args_list:
        image, = call.args
        assert 636 <= image.width <= 638 and image.height == 1018
        assert image.getpixel((image.width // 2, image.height // 2)) == 255
    # 同步后，原始标题仍在，允许新词典识别原来漏读的最后一张。
    updated = AugmentMatcher([a for a in repo.get_all_augments() if a.name != NAMES[3]], [unknown])
    again = tasks.rematch_cards(result, updated)
    assert tuple(m.name for m in again) == (*NAMES[:3], unknown) and again[-1].known_untracked
    assert engine.recognize_image.call_count == 4


def test_four_confident_titles_do_not_need_body_ocr(repo, monkeypatch):
    engine = Mock()
    engine.recognize_lines.return_value = _lines(CENTERS, ("静电力场 - 快步", *NAMES[1:]))
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert tuple(m.name for m in result) == NAMES
    assert tasks.rematch_cards(result, matcher) == result
    engine.recognize_image.assert_not_called()
    engine.recognize_cards_fast.assert_not_called()


def test_four_titles_with_a_substring_still_check_the_full_card(repo, monkeypatch):
    engine = Mock()
    first_three = ("快步", "虚幻武器", "魔法飞弹")
    engine.recognize_lines.return_value = _lines(CENTERS, (*first_three, ""))
    engine.recognize_cards_fast.return_value = ["获得 暴击律动 加成"]
    engine.recognize_image.side_effect = ["", "", "", "珠光护手\n获得 暴击律动 加成"]
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert tuple(m.name for m in result) == (*first_three, "珠光护手")
    assert tasks.rematch_cards(result, matcher) == result
    assert engine.recognize_image.call_count == 4


@pytest.mark.parametrize("single", [False, True])
def test_f8_sparse_wide_read_keeps_four_crops_for_dictionary_rematch(repo, monkeypatch, single):
    frame = Image.new("L", (2560, 1080))
    monkeypatch.setattr(tasks, "capture_screen", lambda: frame)
    engine = Mock()
    engine.recognize_lines.return_value = _lines(CENTERS, ("", "", "", NAMES[3])) if single else []
    unknown = "蘑菇快递员"
    crops = [NAMES[0], unknown, NAMES[2], "" if single else NAMES[3]]
    engine.recognize_cards_fast.side_effect = [[NAMES[0], "", ""], crops]
    engine.recognize_image.side_effect = [""] * 4
    result = tasks.recognize_cards(engine, repo.snapshot.matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [3, 4]
    assert tuple(m.name for m in result) == (NAMES[0], "", *NAMES[2:])
    assert result.titles.crops == tuple(crops)
    updated = AugmentMatcher(repo.get_all_augments(), [unknown])
    assert tuple(m.name for m in tasks.rematch_cards(result, updated)) == (NAMES[0], unknown, *NAMES[2:])
    assert engine.recognize_image.call_count == 4
    engine.recognize_lines.assert_called_once()


def test_f8_compares_incomplete_three_crops_with_complete_four(repo, monkeypatch):
    engine = Mock()
    engine.recognize_lines.return_value = []
    engine.recognize_cards_fast.side_effect = [[*NAMES[:2], ""], NAMES]
    engine.recognize_image.return_value = ""
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [3, 4]
    assert tuple(m.name for m in result) == NAMES
    assert tasks.rematch_cards(result, matcher) == result
    engine.recognize_image.assert_not_called()


@pytest.mark.parametrize("width, middle_title", [(1920, ""), (2560, NAMES[1])])
def test_f8_single_edge_hit_compares_full_four_and_rematches(repo, monkeypatch, width, middle_title):
    frame = Image.new("L", (width, 1080))
    draw = ImageDraw.Draw(frame)
    for x in CENTERS:
        cx = (width - 1920) // 2 + round(x * 1920)
        draw.rectangle((cx - 7, 429, cx + 7, 441), fill=255)
    grab = Mock(return_value=frame)
    monkeypatch.setattr(tasks, "capture_screen", grab)
    engine = Mock()
    engine.recognize_lines.return_value = _lines(CENTERS, ("", "", "", NAMES[3]))
    # 两种标题框均无命中，或三卡精裁恰好补齐了整卡漏读的中间一张。
    engine.recognize_cards_fast.side_effect = [["", middle_title, ""], [""] * 4]
    unknown = "蘑菇快递员"
    engine.recognize_image.side_effect = [NAMES[0], "", NAMES[2], f"{NAMES[0]}\n{unknown}", *NAMES[1:]]
    result = tasks.recognize_cards(engine, repo.snapshot.matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert tuple(m.name for m in result) == NAMES
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [3, 4]
    for call in engine.recognize_image.call_args_list[3:]:
        image, = call.args
        assert image.height == 1018 and image.getpixel((image.width // 2, image.height // 2)) == 255
    updated = AugmentMatcher([a for a in repo.get_all_augments() if a.name != NAMES[0]], [unknown])
    again = tasks.rematch_cards(result, updated)
    assert tuple(m.name for m in again) == (unknown, *NAMES[1:]) and again[0].known_untracked
    grab.assert_called_once()
    assert engine.recognize_image.call_count == 7


@pytest.mark.parametrize("width", [1920, 2560])
def test_f8_full_four_fills_missing_card_from_isolated_title_after_sync(repo, monkeypatch, width):
    grab = Mock(return_value=Image.new("L", (width, 1080)))
    monkeypatch.setattr(tasks, "capture_screen", grab)
    engine = Mock()
    engine.recognize_lines.return_value = _lines(CENTERS, ("", "", "", "快步（E）"))
    engine.recognize_cards_fast.side_effect = [[""] * 3, [""] * 4]
    engine.recognize_image.side_effect = [""] * 3 + [*NAMES[1:], ""]
    result = tasks.recognize_cards(engine, repo.snapshot.matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert [m.augment_id for m in result] == [1048, 1029, 1328, 2064]
    assert all(m.exact_title and not m.low_confidence for m in result)
    assert tasks.rematch_cards(result, repo.snapshot.matcher) == result
    # 模拟同步后「快步」仅在补充词典中，验证第四槽实际重读了宽带原文。
    updated = AugmentMatcher([a for a in repo.get_all_augments() if a.augment_id != 2064], ["快步"])
    again = tasks.rematch_cards(result, updated)
    assert tuple(m.name for m in again) == (*NAMES[1:], "快步")
    assert again[-1].known_untracked and again[-1].exact_title
    grab.assert_called_once()
    engine.recognize_lines.assert_called_once()
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [3, 4]
    assert engine.recognize_image.call_count == 7


def test_f8_full_four_discards_isolated_title_in_four_card_gutter(repo, monkeypatch):
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    engine = Mock()
    # x=.72 位于三卡末列内，但在四卡第三、四列之间，不能移到第四张。
    engine.recognize_lines.return_value = _lines((.72,), ("快步（E）",))
    engine.recognize_cards_fast.side_effect = [[""] * 3, [""] * 4]
    engine.recognize_image.side_effect = [""] * 3 + [*NAMES[1:], ""]
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert [m.augment_id for m in result] == [1048, 1029, 1328, None]
    assert tasks.rematch_cards(result, matcher) == result


def test_f8_without_title_engine_compares_incomplete_three_full_cards(repo, monkeypatch):
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    engine = Mock(spec=["recognize_image"])
    engine.recognize_image.side_effect = [*NAMES[:2], "", *NAMES]
    result = tasks.recognize_cards(engine, repo.snapshot.matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert tuple(m.name for m in result) == NAMES
    assert tasks.rematch_cards(result, repo.snapshot.matcher) == result
    assert engine.recognize_image.call_count == 7


def test_wrapped_fourth_title_uses_complete_card_text(repo, monkeypatch):
    engine = Mock()
    engine.recognize_lines.return_value = _lines(TIGHT, (*NAMES[:3], "属性叠属性"))
    engine.recognize_image.side_effect = ["", "", "", "属性叠属性\n叠属性！\n获得额外加成"]
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert [m.augment_id for m in result] == [2064, 1048, 1029, 1402]
    assert tasks.rematch_cards(result, matcher) == result


def test_import_gives_edge_glyphs_room_without_relaxing_short_names(repo, tmp_path):
    frame = Image.new("L", (600, 500), 255)
    frame.putpixel((4, 42), 0)
    path = tmp_path / "贴边标题.png"
    frame.save(path)
    engine = Mock(spec=["recognize_image"])

    def read(image):
        if image.width < frame.width:
            return ""
        left = (image.width - frame.width) // 2
        top = (image.height - frame.height) // 2
        assert left > 0 and image.getpixel((left + 4, top + 42)) == 0
        assert image.getpixel((0, top + 42)) == 255
        return "\n".join(["快 步 (E)", *NAMES[1:]])

    engine.recognize_image.side_effect = read
    matcher = repo.snapshot.matcher
    matches = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, path, Event(), lambda: None)
    assert tuple(m.name for m in matches) == NAMES
    assert engine.recognize_image.call_count == 4
    assert matcher.match_title("决步（E）").low_confidence


@pytest.mark.parametrize("layout", ["lines", "columns"])
@pytest.mark.parametrize("count", [3, 4])
def test_plain_test_image_fallback_keeps_all_columns_and_raw_text(repo, tmp_path, layout, count):
    engine = Mock(spec=["recognize_image"])
    path = tmp_path / "测试图.png"
    Image.new("L", (1200, 400)).save(path)
    names = [*NAMES[:count - 1], "蘑菇快递员"]
    if layout == "lines":
        names[0] = "快步 [W]"
        reads = ["\n".join(names)] + [""] * 7
    else:
        reads = [""] + ([""] * 3 if count == 4 else []) + names + ([""] * 4 if count == 3 else [])
    engine.recognize_image.side_effect = ["", "", "", *reads]
    result = tasks.recognize_cards(engine, repo.snapshot.matcher, DEFAULT_OCR_REGIONS, path, Event(), lambda: None)
    assert len(result) == count and not result[-1].recognized
    assert [m.name for m in result[:-1]] == list(NAMES[:count - 1])
    updated = AugmentMatcher(repo.get_all_augments(), [names[-1]])
    assert [m.name for m in tasks.rematch_cards(result, updated)] == ["快步", *names[1:]]


@pytest.mark.parametrize("lines", [
    [*NAMES[:2], "?"],
    [*NAMES[:3], "?"],
    [*NAMES, "说明一", "说明二"],
])
def test_import_incomplete_or_multiline_read_tries_both_column_counts(repo, tmp_path, lines):
    path = tmp_path / "四列整卡.png"
    Image.new("L", (1200, 400)).save(path)
    engine = Mock(spec=["recognize_image"])
    # 即使三等分时恰好也读到了三个卡名，仍须比较四等分结果。
    cards = [f"{name}\n说明" for name in NAMES]
    engine.recognize_image.side_effect = [""] * 3 + ["\n".join(lines)] + cards[:3] + cards
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, path, Event(), lambda: None)
    assert tuple(m.name for m in result) == NAMES
    assert [call.args[0].size for call in engine.recognize_image.call_args_list[4:]] == (
        [(800, 800)] * 3 + [(600, 800)] * 4)
    assert tasks.rematch_cards(result, matcher) == result


@pytest.mark.parametrize("tail", ["虚幻武器 快步", "虚幻武器快", "虚幻武器", "虚幻武器快\n魔法飞弹"])
def test_import_merged_or_inexact_lines_still_check_four_columns(repo, tmp_path, tail):
    path = tmp_path / "合并列.png"
    Image.new("L", (1200, 400)).save(path)
    engine = Mock(spec=["recognize_image"])
    names = ("珠光护手", "暴击律动", "虚幻武器", "快步")
    merged = f"珠光护手\n暴击律动\n{tail}"
    engine.recognize_image.side_effect = [""] * 3 + [merged, *names[:3], *names]
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, path, Event(), lambda: None)
    assert tuple(m.name for m in result) == names
    assert [call.args[0].size for call in engine.recognize_image.call_args_list[-4:]] == [(600, 800)] * 4
    assert tasks.rematch_cards(result, matcher) == result


@pytest.mark.parametrize("lines", ["\n".join(NAMES), ""])
def test_calibrated_import_never_expands_to_four_slots(repo, tmp_path, lines):
    path = tmp_path / "手动校准.png"
    Image.new("L", (1200, 400)).save(path)
    regions = [(x, .25, .2, .45) for x in (.1, .4, .7)]
    engine = Mock()
    engine.recognize_image.side_effect = ["", "", "", lines, *NAMES[:2], ""]
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, regions, path, Event(), lambda: None)
    assert tuple(m.name for m in result) == (*NAMES[:2], "")
    assert tasks.rematch_cards(result, matcher) == result
    engine.recognize_lines.assert_not_called()
    assert engine.recognize_image.call_count == 7


@pytest.mark.parametrize("third_visible", [True, False])
def test_import_keeps_four_positions_unless_three_lines_recognize_more(repo, tmp_path, third_visible):
    path = tmp_path / "四卡缺位.png"
    Image.new("L", (1920, 1080)).save(path)
    engine = Mock()
    names = ("快步（E）", "", NAMES[2] if third_visible else "", NAMES[3])
    engine.recognize_lines.return_value = _lines(CENTERS, names)
    engine.recognize_cards_fast.return_value = [""] * names.count("")
    # 三行总分 3.00 高于带技能标题的 2.96，不能因此挪动已定位的第三、四张。
    flat = (NAMES[0], *NAMES[2:])
    engine.recognize_image.side_effect = [""] * 4 + ["\n".join(flat)] + [""] * 7
    matcher = repo.snapshot.matcher
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, path, Event(), lambda: None)
    assert len(result.titles.regions) == 4 and result.alternatives[0] == (list(flat), True)
    expected = (NAMES[0], "", *NAMES[2:]) if third_visible else flat
    assert tuple(m.name for m in result) == expected
    assert tuple(m.name for m in tasks.rematch_cards(result, matcher)) == expected

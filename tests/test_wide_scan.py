"""宽带坐标、遮挡、补识和低频探测。只使用合成帧，不依赖个人缓存或截图。"""

from threading import Event
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from hextech_aram.config import DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS
from hextech_aram.data.repository import DataRepository
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr import AugmentMatcher, GameAugmentScanner, OcrLine, game_scanner, preprocess
from hextech_aram.ui import tasks
from hextech_aram.ui.augment_copy import recognition_feedback


@pytest.fixture(scope="module")
def matcher():
    return AugmentMatcher(DataRepository(offline=True).get_all_augments(),
                          extra_names=["心灵净化", "卡皮巴拉空投", "雪球扭蛋机"])


def _lines(names=("心 灵 净 化", "暴 击 律 动", "虚 幻 武 器"), dx=0, dy=0):
    # 1920×1080 内容区，宽带左上角为 (307, 335)，文字高度 20px。
    return [OcrLine(name, x + dx - 307 - 40, 432 + dy - 335 - 10, 80, 20)
            for x, name in zip((605, 960, 1315), names)]


@pytest.mark.parametrize("dy", [-43, 0, 43])
@pytest.mark.parametrize("width", [1920, 2560])
def test_single_grab_tracks_shifted_row_and_reuses_static_frame(matcher, monkeypatch, dy, width):
    engine = Mock()
    lines = _lines(dx=46, dy=dy)
    engine.recognize_lines.return_value = [lines[2], *_lines(("珠光护手", "魔法飞弹"), dy=-63),
                                           lines[0], lines[1]]
    grab = Mock(return_value=Image.new("RGB", (1306, 205), "#142536"))
    monkeypatch.setattr(game_scanner, "capture_screen", grab)
    rect = WindowRect(-width, 30, width, 1080)
    scanner = GameAugmentScanner(engine, matcher)
    hit = scanner.scan_frame(rect)
    offset = (width - 1920) // 2
    grab.assert_called_once_with(WindowRect(-width + offset + 307, 365, 1306, 205))
    assert hit.active and [c.augment_id for c in hit.cards] == [None, 1328, 1029]
    assert hit.cards[0].raw_text == "心灵净化"
    for i, card in enumerate(hit.cards):
        x, y, w, h = card.rect_ratio
        assert card.slot_index == i and card.confidence == 1
        assert (x + w / 2) * width == pytest.approx(offset + 605 + 355 * i + 46)
        assert (y + h / 2) * 1080 == pytest.approx(432 + dy)
        assert h * 1080 == pytest.approx(20)
    assert scanner.scan_frame(rect).reused
    engine.recognize_lines.assert_called_once()
    engine.recognize_cards_fast.assert_not_called()


def test_two_distinct_untracked_cards_trigger_without_stat_ids(matcher):
    engine = Mock()
    engine.recognize_lines.return_value = _lines(("雪 球 扭 蛋 机", "卡皮巴拉空投"))
    engine.recognize_cards_fast.return_value = [""]
    result = GameAugmentScanner(engine, matcher).scan_frame(Image.new("L", (1920, 1080)), force=True)
    assert result.active
    assert [card.augment_id for card in result.cards] == [None] * 3
    assert [card.raw_text for card in result.cards] == ["雪球扭蛋机", "卡皮巴拉空投", ""]
    assert [card.confidence for card in result.cards] == [1, 1, 0]


@pytest.mark.parametrize("missing", ["", "完全看不清", "尖端发明冢"])
def test_retry_only_missing_slot_at_average_detected_center(matcher, missing):
    image = Image.new("L", (1920, 1080))
    image.putpixel((1000, 475), 255)
    engine = Mock()
    engine.recognize_lines.return_value = _lines(("心灵净化", missing, "虚幻武器"), dx=40, dy=43)
    engine.recognize_cards_fast.return_value = ["暴击律动"]
    hit = GameAugmentScanner(engine, matcher).scan_frame(image, force=True)
    assert [c.augment_id for c in hit.cards] == [None, 1328, 1029]
    engine.recognize_lines.assert_called_once()
    engine.recognize_cards_fast.assert_called_once()
    crop, = engine.recognize_cards_fast.call_args.args[0]
    assert crop.width == 318 and crop.height == 44
    assert crop.getpixel((crop.width // 2, crop.height // 2)) == 255
    x, y, w, h = hit.cards[1].rect_ratio
    assert (x + w / 2, y + h / 2) == pytest.approx((1000 / 1920, 475 / 1080))


def test_exclusions_use_virtual_desktop_and_mask_local_retry(matcher, monkeypatch):
    engine = Mock()
    engine.recognize_lines.return_value = _lines()
    grab = Mock(side_effect=lambda area: Image.new("L", (area.width, area.height), 155))
    monkeypatch.setattr(game_scanner, "capture_screen", grab)
    rect = WindowRect(-1920, 120, 1920, 1080)
    overlay = WindowRect(-1020, 530, 120, 44)
    hit = GameAugmentScanner(engine, matcher).scan_frame(rect, force=True, exclude_rects=[overlay])
    assert hit.active and [c.augment_id for c in hit.cards] == [None, None, 1029]
    assert not hit.cards[1].raw_text and not hit.cards[1].confidence
    engine.recognize_cards_fast.assert_not_called()
    band = engine.recognize_lines.call_args.args[0]
    assert band.getpixel((960 - 307, 432 - 335)) == 0
    assert band.getpixel((605 - 307, 432 - 335)) == 155


@pytest.mark.parametrize("reason", ["different_rows", "duplicate", "overlay"])
def test_unrelated_or_excluded_lines_cannot_activate_hud(matcher, reason):
    engine = Mock()
    first, second, _ = _lines()
    excluded = []
    if reason == "different_rows":
        second = _lines(dy=42)[1]
    elif reason == "duplicate":
        second = _lines(("心灵净化", "心灵净化"))[1]
    else:
        excluded = [WindowRect(900, 400, 120, 60)]
    engine.recognize_lines.return_value = [first, second]
    engine.recognize_cards_fast.return_value = ["", "", ""]
    image = Image.new("L", (1920, 1080))
    assert not GameAugmentScanner(engine, matcher).scan_frame(image, force=True, exclude_rects=excluded).active
    crops, _ = engine.recognize_cards_fast.call_args.args
    assert [im.size for im in crops] == [(319, 92), (318, 92), (319, 92)]


def test_empty_wide_result_falls_back_to_three_precise_crops(matcher):
    engine = Mock()
    engine.recognize_lines.return_value = []
    engine.recognize_cards_fast.return_value = ["心灵净化", "暴击律动", "虚幻武器"]
    result = GameAugmentScanner(engine, matcher).scan_frame(Image.new("L", (1920, 1080)), force=True)
    assert result.active and [c.augment_id for c in result.cards] == [None, 1328, 1029]
    assert tuple(c.rect_ratio for c in result.cards) == DEFAULT_CARD_TITLE_REGIONS
    engine.recognize_lines.assert_called_once()
    engine.recognize_cards_fast.assert_called_once()


def test_custom_titles_bypass_wide_ocr_and_reuse_two_slots(matcher):
    engine = Mock()
    engine.recognize_cards_fast.side_effect = [["心灵净化", "暴击律动", "虚幻武器"], ["魔法飞弹"]]
    custom = tuple((x, .25, .2, .10) for x in (.1, .4, .7))
    scanner = GameAugmentScanner(engine, matcher, custom)
    image = Image.new("L", (2560, 1080))
    draw = ImageDraw.Draw(image)
    for left in (512, 1280, 2048):
        for x in range(left - 45, left + 45, 6):
            draw.rectangle((x, 310, x + 2, 335), fill=120)
    hit = scanner.scan_frame(image)
    assert hit.active and tuple(c.rect_ratio for c in hit.cards) == custom
    draw.rectangle((1270, 290, 1290, 350), fill=255)
    assert [c.augment_id for c in scanner.scan_frame(image).cards] == [None, 1133, 1029]
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [3, 1]
    engine.recognize_lines.assert_not_called()


def test_rejected_frames_retry_even_if_unchanged_and_flashes_settle(matcher, monkeypatch):
    clock = Mock(return_value=20.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    monkeypatch.setattr(preprocess, "is_likely_augment_strip", lambda _: False)
    engine = Mock()
    engine.recognize_lines.side_effect = [[], _lines()]
    scanner = GameAugmentScanner(engine, matcher)
    dim = Image.new("L", (1920, 1080), 50)
    assert not scanner.scan_frame(dim).active
    for i in range(1, 5):
        clock.return_value = 20 + i * .2
        assert not scanner.scan_frame(dim).active
    clock.return_value = 21.1
    assert not scanner.scan_frame(Image.new("L", dim.size, 255)).active
    clock.return_value = 21.3
    assert not scanner.scan_frame(dim).active
    engine.recognize_lines.assert_called_once()
    clock.return_value = 21.5
    assert scanner.scan_frame(dim).active
    clock.return_value = 100.
    assert scanner.scan_frame(dim).reused
    assert engine.recognize_lines.call_count == 2
    engine.recognize_cards_fast.assert_not_called()


def test_static_dim_titles_get_one_enhanced_retry_after_empty_probe(matcher, monkeypatch):
    clock = Mock(return_value=0.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    frame = Image.new("L", (1920, 1080), 10)
    for x in (605, 960, 1315):
        ImageDraw.Draw(frame).rectangle((x - 15, 420, x + 15, 440), fill=56)
    engine = Mock()
    engine.recognize_lines.return_value = []
    engine.recognize_cards_fast.return_value = ["心灵净化", "暴击律动", "虚幻武器"]
    scanner = GameAugmentScanner(engine, matcher)
    assert not scanner.scan_frame(frame).active
    engine.recognize_cards_fast.assert_not_called()
    clock.return_value = 1.1
    assert scanner.scan_frame(frame).active
    assert engine.recognize_lines.call_count == 2
    engine.recognize_cards_fast.assert_called_once()


def test_gate_cooldown_does_not_clear_animated_cards(matcher, monkeypatch):
    clock = Mock(return_value=0.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    monkeypatch.setattr(preprocess, "is_likely_augment_strip", lambda _: False)
    engine = Mock()
    engine.recognize_lines.return_value = _lines(dy=43)
    frame = Image.new("L", (1920, 1080))
    draw = ImageDraw.Draw(frame)
    for x in (605, 960, 1315):
        draw.rectangle((x - 45, 465, x + 45, 485), fill=90)
    scanner = GameAugmentScanner(engine, matcher)
    assert scanner.scan_frame(frame).active
    draw.rectangle((500, 380, 1450, 390), fill=110)  # 标题上方动画
    clock.return_value = 2.
    assert scanner.scan_frame(frame).reused
    engine.recognize_lines.assert_called_once()
    draw.rectangle((490, 466, 530, 485), fill=120)
    assert scanner.scan_frame(frame).active
    draw.rectangle((490, 466, 530, 485), fill=10)
    for now in (2.2, 2.4, 2.6, 3.1):
        clock.return_value = now
        assert scanner.scan_frame(frame).active
    assert engine.recognize_lines.call_count == 3


def test_manual_calibration_never_superseded_by_default_band(matcher, monkeypatch):
    engine = Mock()
    engine.recognize_image.side_effect = ["心灵净化", "暴击律动", ""]
    frame = Image.new("L", (2560, 1080))
    monkeypatch.setattr(tasks, "capture_screen", lambda: frame)
    regions = [(x, .25, .2, .45) for x in (.1, .4, .7)]
    matches = tasks.recognize_cards(engine, matcher, regions, None, Event(), lambda: None)
    assert [m.name for m in matches] == ["心灵净化", "暴击律动", ""]
    assert [call.args[0].width for call in engine.recognize_image.call_args_list] == [1024] * 3
    engine.recognize_lines.assert_not_called()


@pytest.mark.parametrize("source", ["f8", "file"])
def test_manual_combines_complementary_hits_without_recapture(matcher, monkeypatch, tmp_path, source):
    frame = Image.new("L", (2560, 1080))
    grab, captured = Mock(return_value=frame), Mock()
    monkeypatch.setattr(tasks, "capture_screen", grab)
    path = None
    if source == "file":
        path = tmp_path / "三选一.png"
        frame.save(path)
    engine = Mock()
    engine.recognize_image.side_effect = ["心灵净化", "尖端发明冢", ""]
    engine.recognize_lines.return_value = _lines()[1:]
    engine.recognize_cards_fast.return_value = [""]
    matches = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, path, Event(), captured)
    assert [m.name for m in matches] == ["心灵净化", "暴击律动", "虚幻武器"]
    assert "心灵净化 暂无统计" in recognition_feedback(matches, overlay=True)
    assert matches[0].known_untracked
    assert [call.args[0].width for call in engine.recognize_image.call_args_list] == [638, 636, 638]
    assert engine.recognize_lines.call_args.args[0].size == (1306, 205)
    assert grab.call_count == captured.call_count == int(source == "f8")

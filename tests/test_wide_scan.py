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
    # 1920×1080 内容区，宽带左上角为 (134, 335)，文字高度 20px。
    return [OcrLine(name, x + dx - 134 - 40, 432 + dy - 335 - 10, 80, 20)
            for x, name in zip((605, 960, 1315), names)]


@pytest.mark.parametrize("dy", [-43, 0, 43])
@pytest.mark.parametrize("width", [1920, 2560])
def test_single_grab_tracks_shifted_row_and_reuses_static_frame(matcher, monkeypatch, dy, width):
    engine = Mock()
    lines = _lines(dx=46, dy=dy)
    engine.recognize_lines.return_value = [lines[2], *_lines(("珠光护手", "魔法飞弹"), dy=-63),
                                           lines[0], lines[1]]
    grab = Mock(return_value=Image.new("RGB", (1652, 205), "#142536"))
    monkeypatch.setattr(game_scanner, "capture_screen", grab)
    rect = WindowRect(-width, 30, width, 1080)
    scanner = GameAugmentScanner(engine, matcher)
    hit = scanner.scan_frame(rect)
    offset = (width - 1920) // 2
    grab.assert_called_once_with(WindowRect(-width + offset + 134, 365, 1652, 205))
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
    assert crop.width == 318 and crop.height == 92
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
    assert band.getpixel((960 - 134, 432 - 335)) == 0
    assert band.getpixel((605 - 134, 432 - 335)) == 155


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
    engine.recognize_cards_fast.side_effect = lambda crops, _: [""] * len(crops)
    image = Image.new("L", (1920, 1080))
    assert not GameAugmentScanner(engine, matcher).scan_frame(image, force=True, exclude_rects=excluded).active
    three, four = engine.recognize_cards_fast.call_args_list
    assert [im.size for im in three.args[0]] == [(319, 92), (318, 92), (319, 92)]
    assert [im.size for im in four.args[0]] == [(319, 92)] * 4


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
    assert engine.recognize_lines.call_args.args[0].size == (1652, 205)
    assert grab.call_count == captured.call_count == int(source == "f8")


CUSTOM = tuple((x, .25, .2, .10) for x in (.1, .4, .7))


def _textured_frame(regions=DEFAULT_CARD_TITLE_REGIONS, background=110, ink=195):
    """实心亮块产生局部指纹，缺少暗底和密集笔画，必定落入低频探测。"""
    frame = Image.new("L", (1920, 1080), background)
    draw = ImageDraw.Draw(frame)
    for x, y, w, h in regions:
        cx, cy = round((x + w / 2) * frame.width), round((y + h / 2) * frame.height)
        draw.rectangle((cx - 55, cy - 9, cx + 55, cy + 9), fill=ink)
    return frame


@pytest.fixture
def scan_clock(monkeypatch):
    clock = Mock(return_value=10.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    return clock


def test_bright_custom_calibration_probes_are_bounded_and_require_distinct_titles(matcher, scan_clock):
    frame = _textured_frame(CUSTOM)
    engine = Mock()
    engine.recognize_cards_fast.side_effect = [
        ["珠光护手", "珠光护手", "尖端发明冢"], ["", "", ""], ["珠光护手", "虚幻武器", "心灵净化"],
    ]
    scanner = GameAugmentScanner(engine, matcher, CUSTOM)
    for step in range(20):
        scan_clock.return_value = 10 + step / 10
        assert not scanner.scan_frame(frame).active
    assert engine.recognize_cards_fast.call_count == 2
    scan_clock.return_value = 12.
    result = scanner.scan_frame(frame)
    assert result.active and [card.augment_id for card in result.cards] == [1048, 1029, None]
    assert all(card.rect_ratio == CUSTOM[i] for i, card in enumerate(result.cards))
    assert len(engine.recognize_cards_fast.call_args.args[0]) == 3
    engine.recognize_lines.assert_not_called()


def test_custom_calibration_skips_blank_and_flashing_frames_then_recovers(matcher, scan_clock):
    engine = Mock(spec=["recognize_image"])
    engine.recognize_image.side_effect = ["珠光护手", "虚幻武器", ""]
    scanner = GameAugmentScanner(engine, matcher, CUSTOM)
    blank = Image.new("L", (1920, 1080))
    frame = _textured_frame(CUSTOM)
    assert not scanner.scan_frame(blank).active
    scan_clock.return_value += 2
    assert not scanner.scan_frame(blank).active
    assert not scanner.scan_frame(frame).active
    engine.recognize_image.assert_not_called()
    scan_clock.return_value += 1.1
    assert scanner.scan_frame(frame).active
    assert [call.args[0].size for call in engine.recognize_image.call_args_list] == [(960, 270)] * 3


@pytest.mark.parametrize("label", ["？？？", "???", "？ ？ ？"])
def test_missing_ping_needs_an_exact_title_and_a_second_card(label):
    matcher = DataRepository(offline=True).snapshot.matcher
    ping = matcher.match(label)
    assert ping.known_untracked and ping.name == "？？？" and ping.score == 1
    for noisy in ("？", "？？", "????", "!!!", "???！", "？\n？？", "造成伤害？？？", "说明\n???\n持续5秒"):
        assert not matcher.match(noisy).recognized
    engine = Mock()
    engine.recognize_lines.return_value = _lines((label, "???"))
    engine.recognize_cards_fast.side_effect = lambda crops, _: [""] * len(crops)
    scanner = GameAugmentScanner(engine, matcher)
    image = Image.new("L", (1920, 1080))
    assert not scanner.scan_frame(image, force=True).active
    engine.recognize_lines.return_value = _lines((label, "珠光护手", "虚幻武器"))
    result = scanner.scan_frame(image, force=True)
    assert result.active and result.cards[0].raw_text == "？？？"
    assert result.cards[0].augment_id is None and result.cards[0].confidence == 1


@pytest.mark.parametrize("tail", ["叠属性！", "叠属性！ 2"])
def test_adjacent_wrapped_title_beats_its_prefix_and_covers_both_lines(matcher, tail):
    engine = Mock()
    first, second, third = _lines(("属性叠属性", "珠光护手", "虚幻武器"))
    last = _lines((tail,), dy=24)[0]
    engine.recognize_lines.return_value = [second, last, third, first]
    hit = GameAugmentScanner(engine, matcher).scan_frame(Image.new("L", (1920, 1080)), force=True)
    assert [card.augment_id for card in hit.cards] == [1402, 1048, 1029]
    _, y, _, h = hit.cards[0].rect_ratio
    assert (y * 1080, h * 1080) == pytest.approx((422, 44))
    engine.recognize_cards_fast.assert_not_called()


def test_tall_wrapped_title_keeps_both_lines_in_signature_only(matcher):
    engine = Mock()
    engine.recognize_lines.return_value = [
        OcrLine("属性叠属性", 605 - 134 - 40, 384 - 335, 80, 44),
        OcrLine("叠属性！", 605 - 134 - 40, 436 - 335, 80, 44),
        *_lines()[1:],
    ]
    scanner = GameAugmentScanner(engine, matcher)
    first = scanner.scan_frame(Image.new("L", (1920, 1080)), force=True).cards[0]
    assert first.augment_id == 1402
    _, y, _, h = first.rect_ratio
    assert h == DEFAULT_CARD_TITLE_REGIONS[0][3] and (y + h / 2) * 1080 == pytest.approx(432)
    _, y, _, h = scanner._watch_regions[0]
    assert (y * 1080, h * 1080) == pytest.approx((384, 96))


def test_whole_card_extends_exact_title_fragments_only_across_adjacent_lines(matcher):
    assert matcher.match("属性叠属性\n叠属性！ 2").augment_id == 1402
    assert matcher.match("属性叠属性\n叠属性！获得额外加成").augment_id == 1402
    assert matcher.match("【棱彩】无限\n循环往复\n获得额外加成").name == "无限循环往复"
    assert matcher.match("属性叠属性\n\n叠属性！获得额外加成").augment_id == 1403


@pytest.mark.parametrize("slot,offset", [(0, 61), (1, 24)])
def test_distant_or_different_column_text_cannot_extend_a_title(matcher, slot, offset):
    engine = Mock()
    lines = _lines(("属性叠属性", "珠光护手", "虚幻武器"))
    engine.recognize_lines.return_value = [*lines, _lines(("叠属性！",) * 3, dy=offset)[slot]]
    result = GameAugmentScanner(engine, matcher).scan_frame(Image.new("L", (1920, 1080)), force=True)
    assert [card.augment_id for card in result.cards] == [1403, 1048, 1029]


@pytest.mark.parametrize("body", ["", "\n获得额外加成"])
def test_wide_single_prefix_cannot_overwrite_complete_crop(matcher, body):
    engine = Mock()
    engine.recognize_lines.return_value = _lines(("属性叠属性",))
    engine.recognize_cards_fast.return_value = ["属性叠属性\n叠属性！" + body, "虚幻武器", "暴击律动"]
    result = GameAugmentScanner(engine, matcher).scan_frame(Image.new("L", (1920, 1080)), force=True)
    assert [card.augment_id for card in result.cards] == [1402, 1029, 1328]
    assert result.cards[0].rect_ratio == DEFAULT_CARD_TITLE_REGIONS[0]


@pytest.mark.parametrize("complete_in_card", [True, False])
def test_manual_ocr_prefers_longer_wrapped_read_even_when_other_read_is_confident(
        matcher, monkeypatch, complete_in_card):
    card = "【棱彩】\n属性叠属性\n叠属性！\n获得额外属性"
    assert matcher.match(card).augment_id == 1402
    engine = Mock()
    engine.recognize_image.side_effect = [
        card if complete_in_card else "属性叠属性", "珠光护手", "" if complete_in_card else "虚幻武器",
    ]
    lines = _lines(("属性叠属性", "珠光护手", "虚幻武器"))
    if not complete_in_card:
        lines.append(_lines(("叠属性！",), dy=23)[0])
    engine.recognize_lines.return_value = lines
    monkeypatch.setattr(tasks, "capture_screen", lambda: Image.new("L", (1920, 1080)))
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert [m.augment_id for m in result] == [1402, 1048, 1029]


@pytest.mark.parametrize("shift", [True, False])
def test_unresolved_reroll_watches_full_title_and_retries_even_if_static(matcher, scan_clock, shift):
    engine = Mock()
    engine.recognize_lines.return_value = _lines(("珠光护手", "", "虚幻武器"))
    engine.recognize_cards_fast.side_effect = [[""], ["暴击律动"]]
    frame = _textured_frame()
    scanner = GameAugmentScanner(engine, matcher)
    hit = scanner.scan_frame(frame, force=True)
    assert hit.active and hit.cards[1].confidence == 0
    assert hit.cards[1].rect_ratio == DEFAULT_CARD_TITLE_REGIONS[1]
    scan_clock.return_value += .1
    assert scanner.scan_frame(frame).reused
    if shift:
        # 新字完全位于原先由邻卡推断的 20px 高度外。
        ImageDraw.Draw(frame).rectangle((924, 388, 996, 405), fill=250)
    else:
        scan_clock.return_value += 1
    result = scanner.scan_frame(frame)
    assert [card.augment_id for card in result.cards] == [1048, 1328, 1029]
    assert [call.args[0][0].height for call in engine.recognize_cards_fast.call_args_list] == [92, 92]
    scan_clock.return_value += 5
    assert scanner.scan_frame(frame).reused
    assert engine.recognize_lines.call_count == 2


@pytest.mark.parametrize("cy,top,bottom", [(495, 383, 540), (353, 335, 475)])
def test_unresolved_reroll_watches_and_retries_shifted_band_with_default(matcher, scan_clock, cy, top, bottom):
    frame = _textured_frame()
    draw = ImageDraw.Draw(frame)
    for cx in (605, 1315):
        draw.rectangle((cx - 55, cy - 9, cx + 55, cy + 9), fill=195)
    engine = Mock()
    engine.recognize_lines.return_value = _lines(("珠光护手", "", "虚幻武器"), dy=cy - 432)
    engine.recognize_cards_fast.side_effect = [[""], ["暴击律动"]]
    scanner = GameAugmentScanner(engine, matcher)
    first = scanner.scan_frame(frame, force=True)
    assert first.active and not first.cards[1].confidence
    _, line_y, _, line_h = first.cards[1].rect_ratio
    assert 0 < line_h <= DEFAULT_CARD_TITLE_REGIONS[1][3]
    assert (line_y + line_h / 2) * 1080 == pytest.approx(cy)
    _, y, _, h = scanner._watch_regions[1]
    assert (round(y * 1080), round((y + h) * 1080)) == (top, bottom)
    scan_clock.return_value += .1
    assert scanner.scan_frame(frame).reused

    # 仅在偏移行重随，必须在定时重试前发现变化，且补识时仍包含原框。
    draw.rectangle((920, cy - 9, 1000, cy + 9), fill=250)
    recovered = scanner.scan_frame(frame).cards[1]
    assert recovered.augment_id == 1328
    assert recovered.rect_ratio == first.cards[1].rect_ratio
    crop, = engine.recognize_cards_fast.call_args.args[0]
    assert crop.height == bottom - top
    assert crop.getpixel((crop.width // 2, cy - top)) == 250
    assert crop.getpixel((crop.width // 2, 428 - top)) == 195
    assert scanner._signatures[1] == preprocess.compute_frame_signature(crop)
    assert scanner.scan_frame(frame).reused


def test_custom_unresolved_slot_gets_periodic_single_crop_retry(matcher, scan_clock):
    engine = Mock()
    engine.recognize_cards_fast.side_effect = [["珠光护手", "", "虚幻武器"], ["心灵净化"]]
    scanner = GameAugmentScanner(engine, matcher, CUSTOM)
    frame = _textured_frame(CUSTOM)
    assert scanner.scan_frame(frame).active
    scan_clock.return_value += 1.1
    assert scanner.scan_frame(frame).cards[1].raw_text == "心灵净化"
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [3, 1]


@pytest.mark.parametrize("regions", [DEFAULT_CARD_TITLE_REGIONS, CUSTOM])
def test_corroborated_noisy_short_titles_and_supplemental_typo(regions):
    matcher = DataRepository(offline=True).snapshot.matcher
    engine = Mock()
    names = ["口易损", "大力口", "灵巧口"]
    scanner = GameAugmentScanner(engine, matcher, regions)
    frame = _textured_frame(regions)
    engine.recognize_lines.return_value = _lines(names)
    engine.recognize_cards_fast.return_value = names
    result = scanner.scan_frame(frame, force=True)
    assert [card.augment_id for card in result.cards] == [1092, 1007, 1022]
    assert all(.85 <= card.confidence < 1 for card in result.cards)
    names = ["心灵净华", "珠光护手", "虚幻武器"]
    engine.recognize_lines.return_value = _lines(names)
    engine.recognize_cards_fast.return_value = names
    hit = scanner.scan_frame(frame, force=True)
    assert hit.cards[0].raw_text == "心灵净化" and hit.cards[0].augment_id is None
    assert .85 <= hit.cards[0].confidence < 1


def test_title_tolerance_is_not_used_for_card_descriptions_or_ambiguous_typos(matcher):
    for value in ("口易损", "心灵净华", "你的力量提高", "获得额外属性", "大力口"):
        assert matcher.match(value).low_confidence
    ambiguous = AugmentMatcher([], ["心灵净化", "心灵净花", "星光剑"])
    for value in ("心灵净华", "心魂净华", "星光箭"):
        assert ambiguous.match_title(value).low_confidence
    assert matcher.match_title("口易损\n额外加成").low_confidence


def test_unique_supplemental_typo_does_not_lose_to_tracked_substring():
    matcher = DataRepository(offline=True).snapshot.matcher
    match = matcher.match_title("任物：钢化你心")
    assert match.known_untracked and match.name == "任务：钢化你心" and not match.low_confidence
    assert matcher.match_title("钢化你心").matched


@pytest.mark.parametrize("regions", [DEFAULT_CARD_TITLE_REGIONS, CUSTOM])
def test_fade_in_bypasses_only_the_previous_failed_frame(matcher, monkeypatch, scan_clock, regions):
    monkeypatch.setattr(preprocess, "is_likely_augment_strip", lambda image: True)
    engine = Mock()
    engine.recognize_lines.return_value = []
    attempts = [3, 4] if regions == DEFAULT_CARD_TITLE_REGIONS else [3]
    engine.recognize_cards_fast.side_effect = [[""] * n for n in attempts] + [["珠光护手", "虚幻武器", "暴击律动"]]
    scanner = GameAugmentScanner(engine, matcher, regions)
    assert not scanner.scan_frame(_textured_frame(regions, ink=150)).active
    scan_clock.return_value += .1
    assert scanner.scan_frame(_textured_frame(regions, ink=153)).reused
    scan_clock.return_value += .1
    assert scanner.scan_frame(_textured_frame(regions, ink=235)).active
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [*attempts, 3]


def test_fade_in_crossing_the_dark_background_gate_can_probe_immediately(matcher, scan_clock):
    def stripes(background, ink):
        image = Image.new("L", (1920, 1080), background)
        draw = ImageDraw.Draw(image)
        for cx in (384, 960, 1536):
            for x in range(cx - 50, cx + 50, 6):
                draw.rectangle((x, 312, x + 2, 337), fill=ink)
        return image

    engine = Mock()
    engine.recognize_cards_fast.side_effect = [["", "", ""], ["珠光护手", "虚幻武器", "暴击律动"]]
    scanner = GameAugmentScanner(engine, matcher, CUSTOM)
    assert not scanner.scan_frame(stripes(72, 121)).active
    scan_clock.return_value += .15
    assert scanner.scan_frame(stripes(85, 240)).active
    assert engine.recognize_cards_fast.call_count == 2


@pytest.mark.parametrize("regions", [DEFAULT_CARD_TITLE_REGIONS, CUSTOM])
def test_two_changed_away_frames_clear_cards_during_probe_cooldown(matcher, scan_clock, regions):
    engine = Mock()
    engine.recognize_lines.return_value = _lines()
    engine.recognize_cards_fast.return_value = ["心灵净化", "暴击律动", "虚幻武器"]
    scanner = GameAugmentScanner(engine, matcher, regions)
    assert scanner.scan_frame(_textured_frame(regions), force=True).active
    engine.reset_mock()
    battle = _textured_frame(regions, ink=145)
    scan_clock.return_value += .1
    assert scanner.scan_frame(battle).active
    scan_clock.return_value += .1
    gone = scanner.scan_frame(battle)
    assert gone.cleared and not gone.active and not gone.cards
    assert not scanner.scan_frame(battle).cleared
    engine.recognize_lines.assert_not_called()
    engine.recognize_cards_fast.assert_not_called()

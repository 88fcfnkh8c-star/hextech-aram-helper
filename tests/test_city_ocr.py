"""合成 16:9 游戏内容，覆盖城市四卡、部分识别和绑定技能的标题。"""

from dataclasses import replace
from itertools import combinations
from threading import Event
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from hextech_aram.config import DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS
from hextech_aram.data.repository import DataRepository
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr import AugmentMatcher, GameAugmentScanner, OcrLine, game_scanner, preprocess
from hextech_aram.ocr.augment_matcher import TITLE_SEGMENT_CONFIDENCE
from hextech_aram.ui import tasks

THREE = (.315, .5, .685)
CITY = (.185, .395, .605, .815)
TIGHT = (.223, .408, .592, .777)
NAMES = ("快步（E）", "暴击律动", "虚幻武器", "珠光手镯：曼舞手雷")
IDS = (2064, 1328, 1029, 3123)


@pytest.fixture(scope="module")
def matcher():
    return DataRepository(offline=True).snapshot.matcher


def _line(cx, text, dy=0):
    # 1080p 下宽带相对 16:9 内容区始于 (134, 335)。超宽屏横向居中，宽带内坐标不变。
    return OcrLine(text, 1920 * cx - 134 - 40, 432 + dy - 335 - 10, 80, 20)


def _row(centers, missing=()):
    return [_line(cx, NAMES[i]) for i, cx in reversed(list(enumerate(centers))) if i not in missing]


def _frame(centers, width=1920):
    image = Image.new("L", (width, 1080), 12)
    draw = ImageDraw.Draw(image)
    for cx in centers:
        x = round(width / 2 + (cx - .5) * 1920)
        for left in range(x - 30, x + 30, 5):
            draw.rectangle((left, 422, left + 2, 442), fill=190)
    return image


@pytest.mark.parametrize("centers", [CITY, TIGHT])
@pytest.mark.parametrize("width", [1920, 2560])
def test_city_row_passes_prefilter_during_probe_cooldown(monkeypatch, matcher, centers, width):
    clock = Mock(return_value=10.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    engine = Mock()
    engine.recognize_lines.side_effect = [[], _row(centers)]
    scanner = GameAugmentScanner(engine, matcher)
    assert not scanner.scan_frame(_frame([], width)).active
    frame = _frame(centers, width)

    def positive(defaults):
        regions = game_scanner.title_regions_for(*frame.size, defaults)
        boxes = game_scanner.region_boxes(frame.size, regions)
        return sum(preprocess.is_likely_augment_strip(frame.crop(box)) for box in boxes)

    assert positive(DEFAULT_CARD_TITLE_REGIONS) < 2 <= positive(DEFAULT_FOUR_CARD_TITLE_REGIONS)
    clock.return_value += .1
    result = scanner.scan_frame(frame)
    assert result.active and not result.reused
    assert tuple(c.augment_id for c in result.cards) == IDS
    for i, card in enumerate(result.cards):
        x, _, w, _ = card.rect_ratio
        assert card.slot_index == i and card.confidence >= .95
        assert (x + w / 2) * width == pytest.approx(width / 2 + 1920 * (centers[i] - .5))
    assert scanner.scan_frame(frame).reused
    assert engine.recognize_lines.call_count == 2
    engine.recognize_cards_fast.assert_not_called()


@pytest.mark.parametrize("centers", [CITY, TIGHT, (.206, .402, .598, .794), (.233, .418, .602, .787)])
@pytest.mark.parametrize("missing", [*combinations(range(4), 1), *combinations(range(4), 2)])
def test_city_partial_row_retries_exact_missing_slots(matcher, centers, missing):
    image = Image.new("L", (2560, 1080))
    for i, cx in enumerate(centers):
        x = 320 + round(cx * 1920)
        ImageDraw.Draw(image).rectangle((x - 6, 425, x + 6, 440), fill=i + 1)
    engine = Mock()
    engine.recognize_lines.return_value = _row(centers, missing)
    engine.recognize_cards_fast.return_value = [NAMES[i] for i in missing]
    result = GameAugmentScanner(engine, matcher).scan_frame(image, force=True)
    assert tuple(c.augment_id for c in result.cards) == IDS
    engine.recognize_cards_fast.assert_called_once()
    for i, crop in zip(missing, engine.recognize_cards_fast.call_args.args[0], strict=True):
        assert crop.height == 92 and 318 <= crop.width <= 319
        assert crop.getpixel((crop.width // 2, crop.height // 2)) == i + 1
        x, _, w, _ = result.cards[i].rect_ratio
        assert (x + w / 2) * 2560 == pytest.approx(320 + 1920 * centers[i], abs=3)


@pytest.mark.parametrize("line_height", [20, 35])
def test_recovered_slot_monitors_the_entire_crop_on_reroll(monkeypatch, matcher, line_height):
    monkeypatch.setattr(game_scanner, "monotonic", lambda: 10.)
    engine = Mock()
    engine.recognize_lines.return_value = [
        replace(line, y=line.y + (line.h - line_height) / 2, h=line_height) for line in _row(CITY, (2,))
    ]
    engine.recognize_cards_fast.side_effect = lambda crops, _: [
        {140: NAMES[2], 255: "珠光护手"}[crop.getextrema()[1]] for crop in crops
    ]
    scanner = GameAugmentScanner(engine, matcher)
    frame = _frame((CITY[0], CITY[1], CITY[3]))
    cx = round(CITY[2] * frame.width)
    # 只有第三张的字在相邻标题的 422..442 之外。重随时其余像素完全不变。
    ink = (cx - 32, 450, cx + 32, 467)
    frame.paste(140, ink)
    first = scanner.scan_frame(frame)
    assert tuple(card.augment_id for card in first.cards) == IDS
    _, y, _, h = first.cards[2].rect_ratio
    assert h == DEFAULT_FOUR_CARD_TITLE_REGIONS[2][3]
    assert (y + h / 2) * frame.height == pytest.approx(432)
    assert scanner.scan_frame(frame).reused
    before = scanner._signatures
    frame.paste(255, ink)
    rerolled = scanner.scan_frame(frame)
    assert not rerolled.reused
    assert tuple(card.augment_id for card in rerolled.cards) == (*IDS[:2], 1048, IDS[3])
    assert [a != b for a, b in zip(before, scanner._signatures, strict=True)] == [False, False, True, False]
    crop, = engine.recognize_cards_fast.call_args.args[0]
    assert crop.height == 92
    assert scanner._signatures[2] == preprocess.compute_frame_signature(crop)
    assert scanner.scan_frame(frame).reused
    assert engine.recognize_lines.call_count == engine.recognize_cards_fast.call_count == 2


@pytest.mark.parametrize("missing", [(), (2,)])
def test_dictionary_reload_refits_city_row_without_stale_three_card_crops(matcher, missing):
    engine = Mock()
    engine.recognize_lines.return_value = _row(CITY, missing)
    engine.recognize_cards_fast.side_effect = [["珠光护手", "", "魔法飞弹"], [""] * 4]
    old = AugmentMatcher([], ["珠光护手", "魔法飞弹"])
    with _frame(CITY, width=2560) as frame:
        reading, matches = game_scanner.recognize_title_reading(frame, engine, old)
    assert len(reading.regions) == 3 and reading.match(old)[1] == matches
    # 新词典可定位两端。三框里的高分错位文字既不能覆盖首卡，也不能填补缺位。
    texts, rematched = reading.match(matcher)
    assert texts == ["" if i in missing else name for i, name in enumerate(NAMES)]
    assert [m.augment_id for m in rematched] == [None if i in missing else aid for i, aid in enumerate(IDS)]
    engine.recognize_lines.assert_called_once()
    assert engine.recognize_cards_fast.call_count == 2


def test_switch_layouts_then_clear_and_redetect_without_forcing(monkeypatch, matcher):
    monkeypatch.setattr(game_scanner, "monotonic", lambda: 1.)
    layouts = (THREE, CITY, THREE, TIGHT)
    engine = Mock()
    engine.recognize_lines.side_effect = [_row(row) for row in (*layouts, THREE)]
    scanner = GameAugmentScanner(engine, matcher)
    for centers in layouts:
        frame = _frame(centers)
        result = scanner.scan_frame(frame)
        assert tuple(c.augment_id for c in result.cards) == IDS[:len(centers)]
        assert scanner.scan_frame(frame).reused
    blank = _frame([])
    assert scanner.scan_frame(blank).active
    assert scanner.scan_frame(blank).cleared
    assert not scanner.scan_frame(blank).active
    assert tuple(c.augment_id for c in scanner.scan_frame(_frame(THREE)).cards) == IDS[:3]
    assert engine.recognize_lines.call_count == 5


def test_masked_fourth_slot_and_periodic_unresolved_retry(monkeypatch, matcher):
    clock = Mock(return_value=10.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    engine = Mock()
    engine.recognize_lines.return_value = _row(CITY)
    frame = _frame(CITY)
    scanner = GameAugmentScanner(engine, matcher)
    overlay = WindowRect(1510, 393, 120, 76)
    result = scanner.scan_frame(frame, exclude_rects=[overlay])
    assert tuple(c.augment_id for c in result.cards) == (*IDS[:3], None)
    engine.recognize_cards_fast.assert_not_called()
    engine.recognize_lines.return_value = _row(CITY, (3,))
    engine.recognize_cards_fast.side_effect = [[""], [NAMES[3]]]
    assert scanner.scan_frame(frame).cards[3].confidence == 0
    clock.return_value += .1
    assert scanner.scan_frame(frame).reused
    clock.return_value += 1.
    assert tuple(c.augment_id for c in scanner.scan_frame(frame).cards) == IDS
    assert engine.recognize_cards_fast.call_count == 2


@pytest.mark.parametrize("width", [1920, 2560])
@pytest.mark.parametrize("centers,missing", [
    ((.233, .418, .602, .787), 3),
    ((.213, .398, .582, .767), 0),
    # 同时落入三卡平移容差和紧凑四卡容差，缺失的边卡仍须进入指纹监测。
    ((.276, .461, .646, .831), 3),
    ((.169, .354, .539, .724), 0),
])
def test_shifted_four_cards_watch_and_recover_missing_edge(monkeypatch, matcher, width, centers, missing):
    monkeypatch.setattr(game_scanner, "monotonic", lambda: 10.)
    engine = Mock()
    engine.recognize_lines.return_value = _row(centers, (missing,))
    engine.recognize_cards_fast.side_effect = [[""], [NAMES[missing]]]
    scanner = GameAugmentScanner(engine, matcher)
    frame = _frame([cx for i, cx in enumerate(centers) if i != missing], width)
    first = scanner.scan_frame(frame, force=True)
    expected = list(IDS)
    expected[missing] = None
    assert [c.augment_id for c in first.cards] == expected
    x, _, w, _ = first.cards[missing].rect_ratio
    assert (x + w / 2) * width == pytest.approx(width / 2 + (centers[missing] - .5) * 1920, abs=3)
    assert scanner.scan_frame(frame).reused
    recovered = scanner.scan_frame(_frame(centers, width))
    assert tuple(c.augment_id for c in recovered.cards) == IDS
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [1, 1]


@pytest.mark.parametrize("title,expected", [
    ("快步（E）", "快步"), ("快步(Q)", "快步"), ("快步 [W]", "快步"), ("快步 - E", "快步"),
    ("快步：R", "快步"), ("P：快步", "快步"), ("快步：恶魔耀光", "快步"),
    ("快步 能量倾泻", "快步"), ("终极闪光：快步", "快步"),
    ("快步：静电力场", "快步"), ("静电力场：快步", "快步"), ("静电力场 - 快步", "快步"),
    ("快 步 ： 静 电 力 场", "快步"), ("快步\n静电力场", "快步"), ("快步 静电力场", "快步"),
    ("静电力场 快步", "快步"), ("静电力场–快步", "快步"), ("快步（E）\n静电力场", "快步"),
    ("静电力场—反冲", "反冲"), ("虹吸·静电力场", "虹吸"), ("虹吸【静电力场】", "虹吸"),
    ("珠光手镯：曼舞手雷", "珠光手镯"), ("保持坚定:静电力场", "保持坚定"),
])
def test_shifted_skill_title_with_exact_delimited_segment(matcher, title, expected):
    match = matcher.match_title(title)
    assert match.name == expected and match.exact_title and match.score >= TITLE_SEGMENT_CONFIDENCE
    engine = Mock()
    engine.recognize_lines.return_value = [_line(THREE[0], title, dy=24), *_row(THREE, (0,))]
    result = GameAugmentScanner(engine, matcher).scan_frame(_frame(THREE), force=True)
    assert tuple(c.augment_id for c in result.cards) == (match.augment_id, *IDS[1:3])
    engine.recognize_cards_fast.assert_not_called()


@pytest.mark.parametrize("title", [
    "快步（Q：超负荷）", "快步(Q:超负荷)", "快步 [Q：超负荷]", "快步【Q：超负荷】",
    "瑞兹 快步（Q：超负荷）",
])
def test_bracketed_skill_collision_uses_outer_augment_in_wide_scan(matcher, title):
    assert matcher.match_title("超负荷").augment_id == 2123
    match = matcher.match_title(title)
    assert match.augment_id == 2064 and match.exact_title and match.score == TITLE_SEGMENT_CONFIDENCE
    engine = Mock()
    engine.recognize_lines.return_value = [_line(CITY[0], title), *_row(CITY, (0,))]
    result = GameAugmentScanner(engine, matcher).scan_frame(_frame(CITY))
    assert tuple(c.augment_id for c in result.cards) == IDS
    engine.recognize_cards_fast.assert_not_called()


@pytest.mark.parametrize("title", ["快步：超负荷", "超负荷 - 快步", "虚幻武器 快步"])
def test_distinct_unbracketed_augment_names_are_ambiguous(matcher, title):
    match = matcher.match_title(title)
    assert match.low_confidence and not match.exact_title
    assert not game_scanner._title_candidates([(0, title, .5, .4, .02)], .166, matcher)


@pytest.mark.parametrize("body", [
    "获得 快步 加成", "获得 力量 加成", "说明：获得 快步 加成", "获得：力量", "获得 快步",
    "每隔三秒：快步", "快步：造成额外伤害", "力量 技能急速",
])
def test_prose_tokens_do_not_promote_short_titles(matcher, body):
    assert matcher.match(body).score < .85
    match = matcher.match_title(body)
    assert match.low_confidence and not match.exact_title


@pytest.mark.parametrize("body", ["获得：力量", "获得 快步"])
def test_prose_in_fourth_title_crop_does_not_skip_full_card_ocr(matcher, monkeypatch, body):
    engine = Mock()
    titles = ("虚幻武器", "魔法飞弹", "暴击律动")
    engine.recognize_lines.return_value = [_line(cx, title) for cx, title in zip(CITY, titles)]
    engine.recognize_cards_fast.return_value = [body]
    engine.recognize_image.side_effect = ["", "", "", "珠光护手"]
    monkeypatch.setattr(tasks, "capture_screen", lambda: _frame(CITY))
    result = tasks.recognize_cards(engine, matcher, DEFAULT_OCR_REGIONS, None, Event(), lambda: None)
    assert engine.recognize_image.call_count == 4
    assert tuple(m.name for m in result) == (*titles, "珠光护手")


def test_column_rejects_prose_even_with_a_confident_long_substring(matcher):
    body = "获得 暴击律动 加成"
    assert not matcher.match_title(body).low_confidence
    assert not game_scanner._title_candidates([(0, body, .5, .4, .02)], .166, matcher)


def test_wrapped_name_and_stacked_skill_subtitle_use_distinct_columns(matcher):
    engine = Mock()
    engine.recognize_lines.return_value = [
        _line(TIGHT[0], "静电力场", dy=4), _line(TIGHT[0], "快步", dy=-20),
        _line(TIGHT[1], "属性叠属性", dy=-12), _line(TIGHT[1], "叠属性！", dy=12),
        *_row(TIGHT, (0, 1)),
    ]
    result = GameAugmentScanner(engine, matcher).scan_frame(_frame(TIGHT))
    assert tuple(c.augment_id for c in result.cards) == (2064, 1402, *IDS[2:])
    engine.recognize_cards_fast.assert_not_called()


def test_skill_title_accepts_extra_dictionary_without_promoting_prose(matcher):
    extra = AugmentMatcher([], ["快步"])
    match = extra.match_title("静电力场：快步")
    assert match.name == "快步" and match.known_untracked and match.score >= .95
    for body in ("获得额外力量", "你的属性得到提升", "移动时可以快步前进", "获得 快步 加成", "获得：力量"):
        assert matcher.match(body).low_confidence
    assert matcher.match_title("移动时可以快步前进").low_confidence


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("single", [False, True])
def test_four_card_prefilter_selects_four_crops_after_sparse_wide_read(matcher, force, single):
    frame = _frame(CITY, width=2560)
    engine = Mock()
    engine.recognize_lines.return_value = [_line(CITY[3], NAMES[3])] if single else []
    engine.recognize_cards_fast.side_effect = lambda crops, _: [
        NAMES[i] if crop.getextrema()[1] == 190 and not (single and i == 3) else ""
        for i, crop in enumerate(crops)
    ]
    scanner = GameAugmentScanner(engine, matcher)
    result = scanner.scan_frame(frame, force=force)
    assert tuple(card.augment_id for card in result.cards) == IDS
    attempts = [4, 3] if single else [4]
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == attempts
    expected = game_scanner.title_regions_for(*frame.size, DEFAULT_FOUR_CARD_TITLE_REGIONS)
    assert tuple(card.rect_ratio for card in result.cards[:3]) == expected[:3]
    assert scanner.scan_frame(frame).reused


@pytest.mark.parametrize("first,second", [(3, 4), (4, 3)])
@pytest.mark.parametrize("duplicate", [False, True])
def test_force_retries_alternate_layout_after_incomplete_crops(matcher, first, second, duplicate):
    engine = Mock()
    engine.recognize_lines.return_value = []
    primary = [NAMES[0]] * first if duplicate else list(NAMES[:2]) + [""] * (first - 2)
    engine.recognize_cards_fast.side_effect = [primary, NAMES[:second]]
    result = GameAugmentScanner(engine, matcher).scan_frame(_frame(CITY if first == 4 else ()), force=True)
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == [first, second]
    assert tuple(card.augment_id for card in result.cards) == IDS[:second]
    expected = DEFAULT_FOUR_CARD_TITLE_REGIONS if second == 4 else DEFAULT_CARD_TITLE_REGIONS
    assert tuple(card.rect_ratio for card in result.cards) == expected


@pytest.mark.parametrize("three,four,count", [("快步（E）", "快步", 4), ("快步", "快步（E）", 3),
                                              ("快步", "快步", 3)])
def test_sparse_crop_ties_use_total_score_then_three_slots(matcher, three, four, count):
    engine = Mock()
    engine.recognize_lines.return_value = []
    engine.recognize_cards_fast.side_effect = [[four, "", "", ""], [three, "", ""]]
    strip = game_scanner._capture_strip(_frame(CITY), DEFAULT_CARD_TITLE_REGIONS, True)
    scan = game_scanner._read_wide(strip, engine, matcher, prefer_four=True)
    assert len(scan.texts) == len(scan.matches) == len(scan.hud_regions) == count
    assert scan.hud_regions == scan.watch_regions == scan.reading.regions and tuple(scan.texts) == scan.reading.crops
    assert scan.reading.match(matcher) == (scan.texts, scan.matches)


def test_probe_with_a_single_hit_never_retries_alternate_layout(matcher):
    engine = Mock()
    engine.recognize_lines.return_value = [_line(THREE[0], NAMES[0])]
    engine.recognize_cards_fast.return_value = ["", "", ""]
    assert not GameAugmentScanner(engine, matcher).scan_frame(_frame(())).active
    engine.recognize_cards_fast.assert_called_once()


@pytest.mark.parametrize("left", ["", NAMES[0]])
def test_isolated_hit_cannot_supply_or_overwrite_a_distant_slot(matcher, left):
    engine = Mock()
    engine.recognize_lines.return_value = [_line(.10, "珠光护手")]
    engine.recognize_cards_fast.side_effect = lambda crops, _: [left, NAMES[1], ""] if len(crops) == 3 else [""] * 4
    frame = _frame(())
    result = GameAugmentScanner(engine, matcher).scan_frame(frame, force=True)
    assert result.active == bool(left)
    reading, matches = game_scanner.recognize_title_reading(frame, engine, matcher)
    assert [m.augment_id for m in matches] == [IDS[0] if left else None, IDS[1], None]
    assert reading.match(matcher)[1] == matches


@pytest.mark.parametrize("cx,crop,expected", [
    (.405, "珠光护手", "珠光护手"),
    (.405, "", ""),
    (THREE[0], "珠光护手", "珠光护手"),
    (THREE[0], "尖端发明冢", "力量"),
    (THREE[0], "", "力量"),
])
def test_isolated_hit_only_fills_unclaimed_slots_inside_card(matcher, cx, crop, expected):
    engine = Mock()
    engine.recognize_lines.return_value = [_line(cx, "力量")]
    engine.recognize_cards_fast.side_effect = lambda crops, _: (
        [crop, *NAMES[1:3]] if len(crops) == 3 else [""] * 4
    )
    frame = _frame(THREE)
    reading, matches = game_scanner.recognize_title_reading(frame, engine, matcher)
    assert [m.name for m in matches] == [expected, *NAMES[1:3]]
    assert reading.match(matcher)[1] == matches
    result = GameAugmentScanner(engine, matcher).scan_frame(frame, force=True)
    assert [card.raw_text for card in result.cards] == [expected, *NAMES[1:3]]


@pytest.mark.parametrize("missing", [(), (2,)])
def test_same_baseline_noise_keeps_the_best_grid_subset(matcher, missing):
    engine = Mock()
    engine.recognize_lines.return_value = [_line(.138, "珠光护手"), *_row(THREE, missing)]
    engine.recognize_cards_fast.side_effect = [[NAMES[2]]] if missing else []
    reading, matches = game_scanner.recognize_title_reading(_frame(THREE), engine, matcher)
    assert [m.augment_id for m in matches] == list(IDS[:3])
    assert reading.match(matcher)[1] == matches
    assert [len(call.args[0]) for call in engine.recognize_cards_fast.call_args_list] == ([1] if missing else [])


@pytest.mark.parametrize("centers,names,expected", [
    ((.185, .50, .815), NAMES[:3], (IDS[0], None, None, IDS[2])),
    ((.26, .56, .71), NAMES[:3], (IDS[0], None, IDS[1], None)),
    # 内外两对分别符合三卡和四卡布局。先比较分数，同分时选更贴近网格的内侧一对。
    ((.15, .30, .70, .85), ("快步", "暴击律动", "虚幻武器（E）", "珠光护手"), (IDS[0], None, None, 1048)),
    ((.15, .30, .70, .85), ("快步", "暴击律动", "虚幻武器", "珠光护手"), (IDS[1], None, IDS[2])),
])
def test_partial_subsets_rank_by_score_then_grid_error(matcher, centers, names, expected):
    engine = Mock()
    engine.recognize_lines.return_value = [_line(cx, name) for cx, name in zip(centers, names, strict=True)]
    engine.recognize_cards_fast.side_effect = lambda crops, _: [""] * len(crops)
    result = GameAugmentScanner(engine, matcher).scan_frame(_frame(centers), force=True)
    assert tuple(c.augment_id for c in result.cards) == expected
    assert len(engine.recognize_cards_fast.call_args.args[0]) == expected.count(None)


@pytest.mark.parametrize("width", [1920, 2560])
@pytest.mark.parametrize("centers", [
    (.26, .37), (.10, .90), (.10, .50, .90), (.10, .28, .77, .92),
])
def test_adjacent_text_runs_and_off_grid_columns_cannot_activate_hud(matcher, width, centers):
    engine = Mock()
    engine.recognize_lines.return_value = _row(centers)
    engine.recognize_cards_fast.side_effect = lambda crops, _: [""] * len(crops)
    frame = _frame(centers, width)
    assert not GameAugmentScanner(engine, matcher).scan_frame(frame, force=True).active
    reading, matches = game_scanner.recognize_title_reading(frame, engine, matcher)
    assert sum(not m.low_confidence for m in matches) < 2
    assert reading.match(matcher)[1] == matches


@pytest.mark.parametrize("width", [1920, 2560])
@pytest.mark.parametrize("dx", [-.03, .03])
@pytest.mark.parametrize("missing", [(), (1,)])
def test_uniform_three_card_shift_preserves_layout_and_retry_slot(matcher, width, dx, missing):
    centers = tuple(cx + dx for cx in THREE)
    engine = Mock()
    engine.recognize_lines.return_value = _row(centers, missing)
    engine.recognize_cards_fast.return_value = [NAMES[1]]
    result = GameAugmentScanner(engine, matcher).scan_frame(_frame(centers, width), force=True)
    assert tuple(card.augment_id for card in result.cards) == IDS[:3]
    for card, cx in zip(result.cards, centers, strict=True):
        x, _, w, _ = card.rect_ratio
        assert (x + w / 2) * width == pytest.approx(width / 2 + (cx - .5) * 1920)


@pytest.mark.parametrize("text,score,exact,expected", [
    ("获得 暴击律动 加成", .97, False, "珠光护手"),
    ("暴击律动：静电力场", .96, True, "暴击律动"),
    ("快步（E）", .96, True, "快步"),
    ("暴击律动\n获得加成", .99, True, "暴击律动"),
    ("暴击律动", 1., True, "暴击律动"),
])
def test_only_exact_titles_override_full_card_line(matcher, text, score, exact, expected):
    card = matcher.match("珠光护手\n获得 暴击律动 加成")
    title = matcher.match_title(text)
    assert card.name == "珠光护手" and card.score == .99
    assert title.score == score and title.exact_title is exact
    assert tasks._combine_titles([card], [title])[0].name == expected

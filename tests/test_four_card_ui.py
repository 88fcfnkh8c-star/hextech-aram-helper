"""不依赖当前桌面、联网数据或真实对局，验证四卡布局及参考统计的展示。"""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from hextech_aram.config import AppSettings, DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS
from hextech_aram.engine.recommender import reroll_hint_text
from hextech_aram.models import DetectedHudCard, HeroAugmentStat
from hextech_aram.monitor import window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr import AugmentMatch, GameAugmentScanner, OcrLine
from hextech_aram.ui import game_hud
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.augment_copy import MYSTERY_NOTE, ocr_notice, recognition_feedback
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.theme import apply_theme


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    apply_theme(instance)
    return instance


def _settle():
    # 浮窗的刷新和折行布局由 Qt 分批投递。
    for _ in range(5):
        QApplication.processEvents()


@pytest.mark.parametrize("centers", [(.185, .395, .605, .815), (.223, .408, .592, .777)])
@pytest.mark.parametrize("width,height,dpr", [(1920, 1080, 1.), (1280, 720, 1.75), (3440, 1440, 1.25)])
def test_four_hud_tags_stay_in_card_order_and_leave_dice_clear(app, monkeypatch, centers, width, height, dpr):
    screen = SimpleNamespace(geometry=lambda: QRect(-width, 40, round(width / dpr), round(height / dpr)),
                             devicePixelRatio=lambda: dpr)
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: [screen], platformName=lambda: "offscreen"))
    window = QWidget()
    controller = Mock(settings=AppSettings())
    hud = game_hud.GameHud(controller, window)
    rect = WindowRect(-width, 40, width, height)
    game = QRect(-width, 40, width, height)
    scale = min(1., 16 * height / (9 * width))
    xs = [.5 + (cx - .5) * scale for cx in centers]
    # 最后一张绑定技能，标题向下偏移，卡底和骰子仍与相邻卡对齐。
    cards = tuple(DetectedHudCard(i, None, "", 0., (x - .02, .413 if i == 3 else .39, .04, .02))
                  for i, x in enumerate(xs))
    try:
        assert len(hud.labels) == 4
        for position in ("inside_bottom", "above", "inside_top", "below"):
            controller.settings.hud_label_position = position
            assert hud.update_cards(rect, cards, [])
            boxes = []
            for x, tag in zip(xs, hud.labels, strict=True):
                assert tag.isVisible() and tag.windowFlags() & Qt.WindowTransparentForInput
                box = game_hud._physical_box(tag.frameGeometry(), screen)
                assert game.contains(box) and abs(box.center().x() - (rect.left + round(x * width))) <= 2
                assert all(not box.intersects(other) for other in boxes)
                boxes.append(box)
                top, bottom = (box.top() - rect.top) / height, (box.bottom() - rect.top) / height
                if position == "inside_bottom":
                    frame = game_hud._title_rect(game, (x - .083 * scale, .167, .166 * scale, .471))
                    assert frame.contains(box) and .525 < top < bottom < .635
                elif position == "above":
                    assert bottom < .167
                elif position == "inside_top":
                    assert .167 < top < bottom < .39
                else:
                    assert .638 < top and (bottom < .675 or top > .713)
        three = tuple(DetectedHudCard(i, None, "", 0., r) for i, r in enumerate(DEFAULT_CARD_TITLE_REGIONS))
        hud.update_cards(rect, three, [])
        assert all(tag.isVisible() for tag in hud.labels[:3]) and not hud.labels[3].isVisible()
        assert len(hud.visible_rects()) == 3
    finally:
        hud.close()
        window.close()


@pytest.fixture
def desktop(app, tmp_path, monkeypatch):
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    c = AppController(offline=True, seed=42, settings_path=tmp_path / "settings.json",
                      db_path=tmp_path / "match.db", icon_dir=tmp_path / "icons")
    monkeypatch.setattr(c, "_start_polling", lambda: None)
    # 在主窗口读取全榜前固定三个统计口径。快步仅在其他英雄有样本。
    bands = c.repo.bundle.bands
    monkeypatch.setattr(bands["all"], "hero_augments", {
        1: [HeroAugmentStat(4_226_486, 2_113_243, .5, False, 1, 2064)],
        50: [HeroAugmentStat(720, 360, .5, False, 50, 1001)],
    })
    monkeypatch.setitem(bands["high"].hero_augments, 50, [
        HeroAugmentStat(800, 440, .55, False, 50, 1002), HeroAugmentStat(800, 400, .5, False, 50, 1048),
    ])
    c.set_hero(50)
    c.set_band("high")
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.show()
        w.overlay.show()
        _settle()
        yield w
    finally:
        w.quit_application()
        _settle()


def _labels(widget):
    return {child.text() for child in widget.findChildren(QLabel) if child.isVisible()}


@pytest.mark.parametrize("dpr", [1., 1.75])
def test_four_card_overlay_leaves_reroll_buttons_clear_at_720p(desktop, monkeypatch, dpr):
    game = QRect(-1280, 40, 1280, 720)
    rect = WindowRect(*game.getRect())
    logical = QRect(game.topLeft(), game.size() / dpr)
    screen = SimpleNamespace(geometry=lambda: logical, availableGeometry=lambda: logical, devicePixelRatio=lambda: dpr)
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: [screen], platformName=lambda: "offscreen"))
    monkeypatch.setattr(desktop.overlay, "screen", lambda: screen)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: (8, rect, True))
    desktop.controller.set_candidates((1001, 1002, 1048, 2064))
    _settle()

    hud = desktop.hud_monitor.hud
    cards = tuple(DetectedHudCard(i, aid, "", 1., region) for i, (aid, region) in enumerate(
        zip(desktop.controller.card_slots, DEFAULT_FOUR_CARD_TITLE_REGIONS, strict=True)))
    assert hud.update_cards(rect, cards, desktop.controller.recommendations)
    _settle()
    overlay = game_hud._physical_box(desktop.overlay.frameGeometry(), screen)
    assert desktop.overlay.isVisible() and game.contains(overlay)
    for card, tag in zip(cards, hud.labels, strict=True):
        x, _, w, _ = card.rect_ratio
        dice = game_hud._title_rect(game, (x, .675, w, .038))
        assert not overlay.intersects(dice)
        assert not overlay.intersects(game_hud._title_rect(game, card.rect_ratio))
        assert tag.isVisible() and not overlay.intersects(game_hud._physical_box(tag.frameGeometry(), screen))


def test_recovered_shifted_title_rerolls_without_moving_the_hud_row(desktop, monkeypatch):
    game = QRect(0, 0, 1920, 1080)
    screen = SimpleNamespace(geometry=lambda: game, devicePixelRatio=lambda: 1.)
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: [screen], platformName=lambda: "offscreen"))
    desktop.overlay.hide()
    monitor, controller = desktop.hud_monitor, desktop.controller
    frame = Image.new("L", (1920, 1080), 12)
    engine = Mock()
    lines = []
    neighbors = ("珠光护手", "暴击律动", "虚幻武器")
    for x, name in zip((355, 758, 1162), neighbors, strict=True):
        lines.append(OcrLine(name, x - 134 - 40, 422 - 335, 80, 20))
        for left in range(x - 30, x + 30, 5):
            frame.paste(190, (left, 422, left + 3, 442))
    engine.recognize_lines.return_value = lines
    shifted = {120: "快步（E）", 220: "魔法飞弹"}
    engine.recognize_cards_fast.side_effect = lambda crops, _: [shifted[crop.getextrema()[1]] for crop in crops]
    scanner = GameAugmentScanner(engine, controller.repo.snapshot.matcher)
    dice = QRect(0, round(.675 * 1080), 1920, round(.038 * 1080))
    # 第四张只在补识带下半部换字，三张邻卡的标题行始终不变。
    for shade, name in ((120, "快步"), (220, "魔法飞弹")):
        frame.paste(shade, (1535, 450, 1595, 468))
        result = scanner.scan_frame(frame)
        assert result.active and not result.reused and len(result.cards) == 4
        titles = [game_hud._title_rect(game, card.rect_ratio) for card in result.cards]
        assert titles[3].contains(QRect(1535, 450, 60, 18))
        for position in ("inside_bottom", "above", "inside_top", "below"):
            controller.settings.hud_label_position = position
            monitor._render(WindowRect(*game.getRect()), result.cards)
            labels = monitor.hud.labels
            assert [label.name for label in labels if label.isVisible()] == [*neighbors, name]
            boxes = [game_hud._physical_box(label.frameGeometry(), screen) for label in labels]
            assert len({box.top() for box in boxes}) == 1
            assert all(not box.intersects(obstacle) for box in boxes for obstacle in (*titles, dice))


def test_four_recommendations_show_same_references_in_all_three_surfaces(desktop, monkeypatch):
    w, c = desktop, desktop.controller
    hud, picker = w.hud_monitor.hud, w.match_view.picker_view
    c.set_candidates((1001, 1002, 1048, 2064))
    assert recognition_feedback(c.candidate_slots) == ocr_notice(4, False) == "叮咚~ 认出 4 / 4 张海克斯啦！"
    cards = tuple(DetectedHudCard(i, slot.augment_id, slot.name, 1., r)
                  for i, (slot, r) in enumerate(zip(c.candidate_slots, DEFAULT_FOUR_CARD_TITLE_REGIONS, strict=True)))
    hud.update_cards(WindowRect(0, 0, 1920, 1080), cards, c.recommendations)
    for width in (356, 760, 384):
        w.resize(QSize(width, 630).grownBy(w.contentsMargins()))
        _settle()
        assert not w.match_view.currentWidget().horizontalScrollBar().maximum()
        assert picker.cards.count() == len(w.overlay.confirm_buttons) == len(picker.confirm_buttons) == 4
        assert [field.text() for field in picker.inputs] == list(c.candidate_texts)
        for surface in (picker, w.overlay):
            assert {"卡1", "卡2", "卡3", "卡4"} <= _labels(surface)
            assert not {"神秘卡", "本分段暂无数据"}.intersection(_labels(surface))
            for rec, button in zip(c.recommendations, surface.confirm_buttons, strict=True):
                assert button.isVisible() and button.isEnabled()
                panel = button.parentWidget()
                i = c.card_slots.index(rec.augment_id)
                labels = _labels(panel)
                assert {f"卡{i + 1}", c.candidate_slots[i].name} <= labels
                if rec.games:
                    assert "参考" not in labels
                    continue
                assert not rec.is_best and rec.action_label == "暂无样本"
                source, sample = ("全英雄", "422.6万场") if i == 3 else ("全分段", "720场")
                assert rec.reference_source == ("global" if i == 3 else "all_band")
                rate = f"{rec.reference_win_rate:.1%}"
                delta = f"{rec.reference_delta:+.1%}"
                tier = f"{rec.reference_tier} {rec.reference_tier_cn}"
                assert {"参考", rate, tier} <= labels
                assert any(delta in text for text in labels)
                assert any(source in text and sample in text and "参考" in text for text in labels)
                tag = hud.labels[i]
                assert tag.isVisible() and tag.action == "参考"
                assert (tag.rate, tag.delta, tag.tier) == (rate, delta, tier)
                assert all(part in tag.accessibleName() for part in (c.candidate_slots[i].name, source, sample))
    # 也验证实际绘制的三行，避免只改了无障碍文本。
    tag = hud.labels[3]
    drawn = []
    original = tag._text

    def record(p, rect, text, *args, **kwargs):
        original(p, rect, text, *args, **kwargs)
        drawn.append(p.fontMetrics().elidedText(text, Qt.ElideRight, rect.width()))

    monkeypatch.setattr(tag, "_text", record)
    for width in (232, 136, 100):
        tag.resize(width, 68)
        drawn.clear()
        tag.grab()
        assert {"参考", tag.tier, "50.0%", tag.delta, "快步", "· 全英雄 422.6万场"} <= set(drawn)
        if width == 232:
            assert "全英雄" in drawn


def test_fourth_slot_manual_correction_untracked_card_and_reset(desktop):
    w, c = desktop, desktop.controller
    picker = w.match_view.picker_view
    c.set_candidates((1001, 1002, 1048, None))
    assert "3 / 4 张海克斯，记得核对卡名" in recognition_feedback(c.candidate_slots)
    w.match_view.live_view.quick_button.click()
    _settle()
    assert len(picker.inputs) == 4 and all(field.isVisible() for field in picker.inputs)
    fourth = picker.inputs[3]
    fourth.setText("快步")
    assert c.card_slots == (1001, 1002, 1048, 2064)
    slots = (*c.candidate_slots[:3], AugmentMatch(None, 1., True, "心灵净化"))
    c.set_candidate_matches(slots, origin="f8")
    c.ocr_finished.emit(slots)
    _settle()
    assert "4 / 4 张，心灵净化 暂无统计" in w.overlay.ocr_feedback.text()
    for surface in (picker, w.overlay):
        assert {"卡4", "心灵净化", "神秘卡", MYSTERY_NOTE} <= _labels(surface)
        assert len(surface.confirm_buttons) == 3
    c.set_candidates((1048, 1001, 1002))
    _settle()
    assert len(picker.inputs) == 3 and not fourth.isVisible() and not fourth.text()
    assert [field.placeholderText()[0] for field in picker.inputs] == list("左中右")
    for surface in (picker, w.overlay):
        assert set("左中右") <= _labels(surface) and "卡4" not in _labels(surface)


def test_quick_search_completes_event_choices_only_in_four_slot_offers(desktop):
    c = desktop.controller
    picker = desktop.match_view.picker_view
    c.set_candidates((3170, 3171, 3172, None))
    fourth = picker.inputs[3]
    fourth.setText("厄")
    fourth.textEdited.emit("厄")
    assert "厄运" in fourth.options.stringList()
    assert c.card_slots == (3170, 3171, 3172, None)
    fourth.setText("厄运")
    assert c.card_slots == (3170, 3171, 3172, 3173)

    c.set_candidates((1001, 1002, None))
    third = picker.inputs[2]
    third.setText("厄运")
    third.textEdited.emit("厄运")
    assert "厄运" not in third.options.stringList()
    assert c.card_slots == (1001, 1002, None)


def test_four_card_reroll_banner_and_tooltip_require_all_four_matches(desktop, monkeypatch):
    c = desktop.controller
    ids = (1001, 1002, 1048, 2064)
    monkeypatch.setitem(c.repo.bundle.bands["high"].hero_augments, 50,
                        [HeroAugmentStat(700, 150, 150 / 700, False, 50, ident) for ident in ids])
    monitor = desktop.hud_monitor
    render = Mock(return_value=True)
    monkeypatch.setattr(monitor.hud, "update_cards", render)
    for fourth in (None, 2064):
        offer = (*ids[:3], fourth)
        # HUD 先独立计算画面的推荐，再与手工录入同一组卡的推荐对照。
        cards = tuple(DetectedHudCard(i, aid, "", 1. if aid else 0., region)
                      for i, (aid, region) in enumerate(zip(offer, DEFAULT_FOUR_CARD_TITLE_REGIONS, strict=True)))
        monitor._render(WindowRect(0, 0, 1920, 1080), cards)
        ranked = render.call_args.args[2]
        c.set_candidates(offer)
        _settle()
        assert ranked == c.recommendations
        for surface in (desktop.match_view.picker_view, desktop.overlay):
            assert (reroll_hint_text(4) in _labels(surface)) == bool(fourth)
            assert reroll_hint_text(3) not in _labels(surface)
            tooltip = surface.confirm_buttons[0].parentWidget().toolTip()
            assert (reroll_hint_text(4) in tooltip) == bool(fourth)
            assert reroll_hint_text(3) not in tooltip


def test_unknown_id_keeps_its_position_without_statistics_or_confirm_button(desktop):
    c = desktop.controller
    c.set_candidates((1001, 1002, 1048, 99999))
    _settle()
    assert c.card_slots == (1001, 1002, 1048, None)
    for surface in (desktop.match_view.picker_view, desktop.overlay):
        assert {"卡4", "海克斯 99999", "神秘卡", MYSTERY_NOTE} <= _labels(surface)
        assert len(surface.confirm_buttons) == 3
    hud = desktop.hud_monitor.hud
    unknown, = c.recommender.recommend_augments(50, [99999])
    card = DetectedHudCard(3, 99999, "", 1., DEFAULT_FOUR_CARD_TITLE_REGIONS[3])
    hud.update_cards(WindowRect(0, 0, 1920, 1080), (card,), [unknown])
    tag = hud.labels[3]
    assert tag.isVisible() and tag.action == "神秘卡" and tag.stats is None
    assert "海克斯 99999" in tag.accessibleName() and "暂无统计" in tag.accessibleName()

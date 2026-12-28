"""把实际绘制的 HUD 贴片合成到白底，检查小字号和联动装提示。"""

import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from hextech_aram.models import AugmentRecommendation
from hextech_aram.ui.cute_icons import cute_icon_pixmap, paint_cute_icon
from hextech_aram.ui.game_hud import _CardTagPanel
from hextech_aram.ui.theme import CYAN, GOLD, MUTED, RED, TEXT, apply_theme

REC = AugmentRecommendation(1, .54, games=700, smoothed_win_rate=.62, delta_win_rate=.114,
                            action_label="首选", tier="S+", tier_cn="夯")
UNKNOWN = AugmentRecommendation(2, 0, action_label="暂无样本", low_sample=True)
LONG_ITEM = SimpleNamespace(name="多米尼克领主的致意")


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    tag = _CardTagPanel()
    tag.mode = "transparent"
    try:
        yield tag
    finally:
        tag.close()


def _render(panel, width):
    panel.resize(width, 68)
    image = QImage(panel.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    panel.render(image)
    return image


def test_transparent_tag_has_no_gap_under_light_band(panel):
    panel.set_card(REC, "战争交响乐")
    image = _render(panel, 208)
    for x in (11, 104, 196):
        assert [image.pixelColor(x, y).alpha() for y in range(6)] == [255, 255, 255, 188, 188, 188]
    assert image.pixelColor(0, 0).alpha() == 0


@pytest.mark.parametrize("size", [16, 18, 32])
def test_vector_icons_are_distinct_antialiased_and_confined_to_paint_rect(panel, size):
    rendered = []
    for kind in ("best", "pick", "reroll", "mystery"):
        icon = cute_icon_pixmap(kind, size).toImage()
        assert icon.width() == icon.height() == size
        assert icon.hasAlphaChannel() and icon.pixelColor(0, 0).alpha() == 0
        alphas = [icon.pixelColor(x, y).alpha() for x in range(size) for y in range(size)]
        assert sum(a == 255 for a in alphas) > size * size / 4
        assert sum(0 < a < 255 for a in alphas) > size
        assert icon not in rendered
        rendered.append(icon)
        frame = QImage(size + 8, size + 8, QImage.Format_ARGB32_Premultiplied)
        frame.fill(Qt.transparent)
        rect = QRect(4, 4, size, size)
        with QPainter(frame) as painter:
            painter.setPen(QColor("#123456"))
            before = painter.worldTransform(), painter.pen(), painter.renderHints()
            paint_cute_icon(painter, rect, kind)
            assert (painter.worldTransform(), painter.pen(), painter.renderHints()) == before
        # 画布平移后，渐变采样插值的尾数可能差一个色阶。
        crop = frame.copy(rect)
        assert max(abs(a - b) for a, b in zip(crop.constBits(), icon.constBits())) <= 1
        assert all(frame.pixelColor(x, y).alpha() == 0
                   for x in range(frame.width()) for y in range(frame.height()) if not rect.contains(x, y))


@pytest.mark.parametrize("rec, badge, mood", [
    (REC, "闭眼冲", "天胡！"),
    (replace(REC, tier="S", tier_cn="猛", delta_win_rate=.04), "就选它", "超搭~"),
    (replace(REC, action_label="可选", tier="A", tier_cn="香", delta_win_rate=.01), "不错哟", "超搭~"),
    (replace(REC, action_label="可选", tier="B", tier_cn="稳", delta_win_rate=0), "稳稳拿", "稳哒~"),
    (replace(REC, action_label="可选", tier="C", tier_cn="悬", delta_win_rate=-.02), "稳稳拿", "小心哟"),
    (replace(REC, action_label="建议重随", tier="D", tier_cn="逃", delta_win_rate=-.12), "快换掉", "快溜~"),
    (replace(REC, low_sample=True, smoothed_win_rate=1, delta_win_rate=1), "闭眼冲", "开盲盒"),
    (replace(REC, linked_items=(LONG_ITEM,)), "闭眼冲", "天胡！"),
    (replace(UNKNOWN, linked_items=(LONG_ITEM,)), "神秘卡", ""),
    (UNKNOWN, "神秘卡", ""),
    (None, "…瞅瞅看", "…正在瞅卡"),
])
def test_three_rows_fit_without_overlap_at_every_hud_width(panel, monkeypatch, rec, badge, mood):
    name = "属性叠属性叠属性！"
    panel.set_card(rec, name)
    assert panel.action == badge
    draws = {}
    draw = panel._text

    def record(painter, rect, text, size, color, **kwargs):
        draw(painter, rect, text, size, color, **kwargs)
        metrics = painter.fontMetrics()
        visible = metrics.elidedText(text, Qt.ElideRight, rect.width())
        flags = kwargs.get("align", Qt.AlignLeft) | Qt.AlignVCenter
        mapped = painter.worldTransform().mapRect(rect)
        draws[text] = SimpleNamespace(rect=rect, mapped=mapped, size=size, color=color, visible=visible,
                                      bounds=metrics.boundingRect(rect, flags, visible))

    monkeypatch.setattr(panel, "_text", record)
    for width in range(90, 241):
        draws.clear()
        _render(panel, width)
        lines = list(draws)
        for i, field in enumerate(draws.values()):
            assert field.rect.contains(field.bounds)
            assert panel.rect().contains(field.mapped)
            assert not any(field.rect.intersects(other.rect) for other in list(draws.values())[:i])
        if rec is None:
            assert lines == [mood]
            continue
        assert draws[badge].size == 11 and draws[badge].visible == badge
        if not rec.games:
            assert lines == [badge, name, "暂无统计 · 先当盲盒瞅瞅~"]
            assert draws[name].size == 12 and draws[lines[2]].color == MUTED
            assert panel.icon_kind == "mystery"
            continue
        for text in (panel.tier, panel.rate, panel.delta, name):
            assert draws[text].visible == text
        assert draws[panel.tier].size == 11 and draws[name].size == 11
        assert draws[badge].rect.top() == draws[panel.tier].rect.top() < draws[panel.rate].rect.top()
        assert draws[panel.rate].rect.top() == draws[panel.delta].rect.top() < draws[name].rect.top()
        assert 13 <= draws[panel.rate].size <= 15 and draws[panel.rate].color == TEXT
        assert draws[panel.delta].color == (CYAN if rec.delta_win_rate >= 0 else RED)
        if width >= 166:
            assert draws[mood].size == 11 and draws[mood].visible == mood
            assert draws[panel.rate].size == 15 and draws[panel.delta].size == 12
        if width >= 220:
            assert draws[panel.context].visible.startswith("联动·" if rec.linked_items else "· 700场")


def test_zero_sample_tag_falls_back_to_placeholder_without_name_or_link(panel, monkeypatch):
    panel.set_card(UNKNOWN, "")
    draws = []
    monkeypatch.setattr(panel, "_text", lambda p, rect, text, *args, **kwargs: draws.append(text))
    _render(panel, 166)
    assert draws == ["？神秘盲盒"]


@pytest.mark.parametrize("name", ["弹跳蜜蜂", "战争交响乐", "嗡嗡怪兽"])
def test_small_glyphs_over_white_snow(panel, name, monkeypatch):
    panel.set_card(REC, name)
    boxes = {}
    draw = panel._text

    def record(painter, rect, text, *args, **kwargs):
        draw(painter, rect, text, *args, **kwargs)
        boxes[text] = rect

    monkeypatch.setattr(panel, "_text", record)
    image = _render(panel, 166)
    fog = image.pixelColor(7, 34)
    assert fog.alpha() == 188
    assert all(abs(a - b) <= 1 for a, b in zip(fog.getRgb(), (6, 17, 33, 188)))
    assert image.pixelColor(0, 67).alpha() == 0
    snow = QImage(image.size(), QImage.Format_RGB32)
    snow.fill(Qt.white)
    with QPainter(snow) as painter:
        painter.drawImage(0, 0, image)

    # 每个 11px 字格都有高亮笔画、柔和落影，没有接近纯黑的粗描边。
    for i in range(len(name)):
        left = boxes[name].left() + i * 11
        values = [snow.pixelColor(x, y).green() for x in range(left, left + 11) for y in range(47, 65)]
        assert 10 < min(values) < 75 and max(values) > 210


@pytest.mark.parametrize("mode, opacity", [("transparent", 188), ("translucent", 219), ("solid", 250)])
def test_linked_item_and_games_share_bottom_row_with_name(panel, monkeypatch, mode, opacity):
    panel.mode = mode
    panel.set_card(replace(REC, linked_items=(SimpleNamespace(name="风暴狂涌"),)), "战争交响乐")
    draws = {}
    draw = panel._text

    def record(painter, rect, text, size, color, **kwargs):
        draw(painter, rect, text, size, color, **kwargs)
        draws[text] = (rect, color, painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width()))

    monkeypatch.setattr(panel, "_text", record)
    image = _render(panel, 208)
    assert image.pixelColor(7, 34).alpha() == opacity
    assert image.pixelColor(30, 1) != image.pixelColor(75, 1)
    link, color, visible = draws["联动·风暴狂涌"]
    assert color == GOLD and visible == "联动·风暴狂涌"
    assert link.left() > draws["战争交响乐"][0].right() and link.top() == draws["战争交响乐"][0].top()
    assert "联动·风暴狂涌" in dict(panel.rows)

    draws.clear()
    _render(panel, 128)
    assert draws["战争交响乐"][2] == "战争交响乐"
    assert draws["联动·风暴狂涌"][2].endswith("…")

    draws.clear()
    panel.set_card(replace(REC, games=21000), "弹跳蜜蜂")
    _render(panel, 166)
    assert "弹跳蜜蜂" in draws and "联动·风暴狂涌" not in draws
    assert draws["· 2.1万场"][2] == "· 2.1万场"

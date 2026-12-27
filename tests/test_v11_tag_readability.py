"""把实际绘制的 HUD 贴片合成到白底，检查小字号和联动装提示。"""

import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from hextech_aram.models import AugmentRecommendation
from hextech_aram.ui.game_hud import _CardTagPanel
from hextech_aram.ui.theme import apply_theme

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
    panel.resize(width, 66)
    image = QImage(panel.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    panel.render(image)
    return image


def test_transparent_tag_has_no_gap_under_light_band(panel):
    panel.set_card(REC, "战争交响乐")
    image = _render(panel, 208)
    for x in (11, 104, 196):
        assert [image.pixelColor(x, y).alpha() for y in range(6)] == [255, 255, 255, 112, 112, 112]
    assert image.pixelColor(0, 0).alpha() == 0


@pytest.mark.parametrize("rec, badge, mood", [
    (REC, "★ 闭眼冲", "天胡！"),
    (replace(REC, tier="S", tier_cn="猛", delta_win_rate=.04), "★ 就选它", "超搭~"),
    (replace(REC, action_label="可选", tier="A", tier_cn="香", delta_win_rate=.01), "✦ 不错哟", "超搭~"),
    (replace(REC, action_label="可选", tier="B", tier_cn="稳", delta_win_rate=0), "✦ 稳稳拿", "稳哒~"),
    (replace(REC, action_label="可选", tier="C", tier_cn="悬", delta_win_rate=-.02), "✦ 稳稳拿", "小心哟"),
    (replace(REC, action_label="建议重随", tier="D", tier_cn="逃", delta_win_rate=-.12), "↻ 快换掉", "快溜~"),
    (replace(REC, low_sample=True, smoothed_win_rate=1, delta_win_rate=1), "★ 闭眼冲", "开盲盒"),
    (replace(REC, linked_items=(LONG_ITEM,)), "★ 闭眼冲", "联动装"),
    (replace(UNKNOWN, linked_items=(LONG_ITEM,)), "？神秘卡", ""),
    (UNKNOWN, "？神秘卡", ""),
    (None, "…瞅瞅看", "…正在瞅卡"),
])
def test_complete_text_without_overlap_at_every_hud_width(panel, monkeypatch, rec, badge, mood):
    name = "属性叠属性叠属性！"
    panel.set_card(rec, name)
    assert panel.action == badge
    draws = []
    draw = panel._text

    def record(painter, rect, text, *args, **kwargs):
        draw(painter, rect, text, *args, **kwargs)
        metrics = painter.fontMetrics()
        assert metrics.elidedText(text, Qt.ElideRight, rect.width()) == text
        flags = kwargs.get("align", Qt.AlignLeft) | Qt.AlignVCenter
        assert rect.contains(metrics.boundingRect(rect, flags, text))
        assert panel.rect().contains(rect)
        assert not any(rect.intersects(other) for _, other in draws)
        draws.append((text, rect))

    monkeypatch.setattr(panel, "_text", record)
    for width in range(90, 241):
        draws.clear()
        _render(panel, width)
        lines = [text for text, _ in draws]
        if rec is None:
            assert lines == [mood]
            continue
        if not rec.games:
            caption = f"联动·{LONG_ITEM.name}" if rec.linked_items else name
            assert lines[0] == badge and "".join(lines[1:]) == caption
            continue
        assert badge in lines
        assert {panel.tier, panel.rate, panel.delta} <= set(lines)
        if width >= 166:
            assert mood in lines
        assert (LONG_ITEM.name if rec.linked_items else name) in "".join(lines)


def test_zero_sample_tag_falls_back_to_placeholder_without_name_or_link(panel, monkeypatch):
    panel.set_card(UNKNOWN, "")
    draws = []
    monkeypatch.setattr(panel, "_text", lambda p, rect, text, *args, **kwargs: draws.append(text))
    _render(panel, 166)
    assert draws == ["？神秘盲盒"]


@pytest.mark.parametrize("name", ["弹跳蜜蜂", "战争交响乐", "嗡嗡怪兽"])
def test_small_glyphs_over_white_snow(panel, name):
    panel.set_card(REC, name)
    image = _render(panel, 166)
    fog = image.pixelColor(80, 34)
    assert 96 <= fog.alpha() <= 112 and fog.blue() > fog.green() > fog.red()
    assert image.pixelColor(0, 65).alpha() == 0
    snow = QImage(image.size(), QImage.Format_RGB32)
    snow.fill(Qt.white)
    with QPainter(snow) as painter:
        painter.drawImage(0, 0, image)

    # 每个 11px 字格都有高亮笔画、柔和落影，没有接近纯黑的粗描边。
    for i in range(len(name)):
        left = image.width() - 5 - (i + 1) * 11
        values = [snow.pixelColor(x, y).green() for x in range(left, left + 11) for y in range(34, 59)]
        assert 25 < min(values) < 100 and max(values) > 220


@pytest.mark.parametrize("mode, opacity", [("transparent", 112), ("translucent", 219), ("solid", 250)])
def test_linked_item_fits_lower_right_without_clipping(panel, monkeypatch, mode, opacity):
    panel.mode = mode
    panel.set_card(replace(REC, linked_items=(SimpleNamespace(name="风暴狂涌"),)), "战争交响乐")
    draws = {}
    draw = panel._text

    def record(painter, rect, text, *args, **kwargs):
        draw(painter, rect, text, *args, **kwargs)
        assert painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width()) == text
        draws[text] = rect

    monkeypatch.setattr(panel, "_text", record)
    image = _render(panel, 208)
    assert image.pixelColor(80, 34).alpha() == opacity
    assert image.pixelColor(30, 1) != image.pixelColor(75, 1)
    link = draws["联动·风暴狂涌"]
    assert link.left() > draws[panel.delta].right() and link.top() > draws["战争交响乐"].bottom()
    assert "联动·风暴狂涌" in dict(panel.rows)

    draws.clear()
    _render(panel, 166)
    assert draws["联动装"].bottom() < draws["风暴狂涌"].top()
    assert draws["风暴狂涌"].left() > draws[panel.delta].right()

    draws.clear()
    panel.set_card(REC, "弹跳蜜蜂")
    _render(panel, 166)
    assert "弹跳蜜蜂" in draws and "联动装" not in draws and "风暴狂涌" not in draws

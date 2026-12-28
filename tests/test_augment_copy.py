"""短句只取决于引擎给出的动作、样本和展示数据。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from hextech_aram.models import AugmentRecommendation
from hextech_aram.ui.augment_copy import (
    action_icon, action_text, card_comment, confirm_text, hud_mood, hud_placeholder, ocr_notice,
)


REC = AugmentRecommendation(1, .54, smoothed_win_rate=.54, games=700, delta_win_rate=.04,
                            action_label="首选", tier="S", tier_cn="猛", is_best=True)


@pytest.mark.parametrize("action,tier,delta,expected", [
    ("首选", "S+", .049, "闭眼冲"),
    ("首选", "S", .58 - .53, "闭眼冲"),
    ("首选", "S", .04999, "就选它"),
    ("首选", "B", 0., "就选它"),
    ("可选", "S+", .06, "不错哟"),
    ("可选", "A", .01, "不错哟"),
    ("可选", "B", .00999, "稳稳拿"),
    ("可选", "C", -.024, "稳稳拿"),
    ("建议重随", "C", -.025, "快换掉"),
    ("建议重随", "D", -.04, "快换掉"),
])
def test_badges_follow_action_even_if_first_in_ranking(action, tier, delta, expected):
    rec = replace(REC, action_label=action, tier=tier, delta_win_rate=delta)
    assert action_text(rec) == expected
    assert action_icon(rec) == {"首选": "best", "可选": "pick", "建议重随": "reroll"}[action]
    assert confirm_text(rec) == ("就它啦" if action == "首选" else "选它")
    assert confirm_text(rec, overlay=True) == ("就它啦" if action == "首选" else "选这个")
    assert (rec.action_label, rec.tier, rec.delta_win_rate) == (action, tier, delta)


@pytest.mark.parametrize("changes,keyword,mood", [
    (dict(tier="S+", delta_win_rate=.05), "天胡", "天胡！"),
    (dict(), "开团", "超搭~"),
    (dict(tier="A", delta_win_rate=.02), "超搭", "超搭~"),
    (dict(tier="B", delta_win_rate=.001), "雪球", "稳哒~"),
    (dict(tier="C", delta_win_rate=-.02, action_label="可选"), "没骰子", "小心哟"),
    (dict(tier="C", delta_win_rate=-.02, action_label="可选", is_best=False), "有点悬", "小心哟"),
    (dict(tier="D", delta_win_rate=-.04, action_label="建议重随"), "快溜", "快溜~"),
    (dict(strategy="highroll"), "冲上限", "超搭~"),
    (dict(strategy="highroll", low_sample=True), "开盲盒", "开盲盒"),
    (dict(strategy="highroll", tier="B", delta_win_rate=-.001), "雪球", "稳哒~"),
])
def test_card_comment_and_hud_mood(changes, keyword, mood):
    rec = replace(REC, **changes)
    assert keyword in card_comment(rec)
    assert hud_mood(rec) == mood


def test_links_never_hide_risk_or_create_a_rating():
    rec = replace(REC, linked_items=(SimpleNamespace(name="风暴狂涌"),))
    assert "风暴狂涌" in card_comment(rec)
    assert "样本不多" in card_comment(replace(rec, low_sample=True))
    assert "快溜" in card_comment(replace(rec, action_label="建议重随"))
    missing = AugmentRecommendation(2, 0, action_label="暂无样本", linked_items=rec.linked_items)
    assert "盲盒" in card_comment(missing)
    assert action_text(missing) == "神秘卡" and hud_placeholder(missing) == "？神秘盲盒"
    assert action_icon(missing) == "mystery"
    assert action_text(None) == "…瞅瞅看" and hud_placeholder(None) == "…正在瞅卡"


def test_ocr_notices_keep_retry_and_verification_instructions():
    assert "再试一次" in ocr_notice(0, True)
    assert "主窗口校准" in ocr_notice(0, True, overlay=True)
    for count in (1, 2, 3):
        assert f"{count} / 3 张海克斯，记得核对卡名" in ocr_notice(count, True)
    assert ocr_notice(3, False) == "叮咚~ 认出 3 / 3 张海克斯啦！"

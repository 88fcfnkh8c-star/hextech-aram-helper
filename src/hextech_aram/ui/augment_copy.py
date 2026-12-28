"""三处推荐界面共用的短句。只读推荐结果，不用展示文字判断强度。"""

from ..models import AugmentRecommendation

NO_SAMPLE = "本分段暂无数据"
MYSTERY_BADGE = "神秘卡"
MYSTERY_NOTE = "卡名认出来啦，暂无统计，先当盲盒瞅瞅~"


def action_key(rec: AugmentRecommendation | None) -> str:
    if rec is None:
        return "待识别"
    if not rec.games:
        return "暂无样本"
    return rec.action_label or ("首选" if rec.is_best else "可选")


def _jackpot(rec: AugmentRecommendation) -> bool:
    # 与引擎的梯队边界采用相同精度，避免浮点相减后刚好差一位。
    return rec.tier == "S+" or round(rec.delta_win_rate, 10) >= .05


def action_icon(rec: AugmentRecommendation | None) -> str:
    return {"首选": "best", "可选": "pick", "建议重随": "reroll"}.get(action_key(rec), "mystery")


def action_text(rec: AugmentRecommendation | None) -> str:
    action = action_key(rec)
    if rec is None:
        return "…瞅瞅看"
    if action == "首选":
        return "闭眼冲" if _jackpot(rec) else "就选它"
    if action == "可选":
        return "不错哟" if round(rec.delta_win_rate, 10) >= .01 else "稳稳拿"
    return "快换掉" if action == "建议重随" else MYSTERY_BADGE


def tier_text(rec: AugmentRecommendation) -> str:
    return f"{rec.tier} {rec.tier_cn}".strip()


def confirm_text(rec: AugmentRecommendation, *, overlay: bool = False) -> str:
    if action_key(rec) == "首选":
        return "就它啦"
    return "选这个" if overlay else "选它"


def hud_placeholder(rec: AugmentRecommendation | None) -> str:
    return "…正在瞅卡" if rec is None else "？神秘盲盒"


def hud_mood(rec: AugmentRecommendation) -> str:
    if action_key(rec) == "建议重随":
        return "快溜~"
    if not rec.games or rec.low_sample:
        return "开盲盒"
    if _jackpot(rec):
        return "天胡！"
    if rec.tier in ("S", "A"):
        return "超搭~"
    return "小心哟" if rec.tier == "C" else "稳哒~"


def card_comment(rec: AugmentRecommendation) -> str:
    """有风险时优先说明，联动装备仍可从图标和详情查看。"""
    if not rec.games:
        return "神秘盲盒，想试试手气吗？"
    reroll = action_key(rec) == "建议重随"
    if rec.low_sample:
        return "样本不多，有骰子就换一张~" if reroll else "样本不多，像开盲盒~"
    if reroll:
        return "这手有点亏，换张试试？" if rec.tier == "C" else "这张有点悬，咱们快溜~"
    if rec.is_best and rec.tier == "C":
        return "这组里它更稳，没骰子就拿它~"
    if rec.tier == "C":
        return "有点悬，再瞅瞅旁边的~"
    if rec.linked_items:
        return f"「{rec.linked_items[0].name}」来助阵！"
    if rec.strategy == "highroll" and rec.delta_win_rate > 0:
        return "想追胡？这张能冲上限！"
    if _jackpot(rec):
        return "天胡啦！这波咱们一起冲~"
    if rec.tier == "S":
        return "强强联手，咱们上桥开团！"
    if rec.tier == "A":
        return "和你的英雄超搭，团战走起！" if rec.is_best else "这张也香，搭起来很顺手~"
    if not rec.is_best and rec.delta_win_rate <= -.0005:
        return "略低于基准，先留个备选~"
    if not rec.is_best and rec.delta_win_rate >= .0005:
        return "小赚一点，也挺香~"
    return "先稳一波，等下个雪球~"


def ocr_notice(count: int, check_names: bool, *, overlay: bool = False) -> str:
    if not count:
        if overlay:
            return "咦，没瞅见海克斯卡片呀~ 再试一次或去主窗口校准吧！"
        return "咦，没瞅见海克斯~ 再试一次或校准吧"
    if check_names:
        return f"认出 {count} / 3 张海克斯，记得核对卡名哟~"
    return f"叮咚~ 认出 {count} / 3 张海克斯啦！"


def recognition_feedback(matches, *, overlay=False) -> str:
    count = sum(m.recognized for m in matches)
    check = count < 3 or any(m.low_confidence for m in matches)
    names = "、".join(m.name for m in matches if m.known_untracked and not m.low_confidence)
    if names:
        return f"认出 {count} / 3 张，{names} 暂无统计" + ("，请核对卡名" if check else "")
    return "" if overlay and not check else ocr_notice(count, check, overlay=overlay)

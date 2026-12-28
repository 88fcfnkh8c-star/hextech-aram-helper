"""三处推荐界面共用的短句。只读推荐结果，不用展示文字判断强度。"""

from dataclasses import dataclass

from ..models import AugmentRecommendation

NO_SAMPLE = "本分段暂无数据"
MYSTERY_BADGE = "神秘卡"
MYSTERY_NOTE = "卡名认出来啦，暂无统计，先当盲盒瞅瞅~"


def slot_label(index: int, total: int) -> str:
    return "左中右"[index] if total == 3 and 0 <= index < 3 else f"卡{index + 1}"


def games_text(games: int) -> str:
    return f"{games / 10000:.1f}万场" if games >= 10000 else f"{games}场"


def has_reference(rec: AugmentRecommendation) -> bool:
    return not rec.games and rec.reference_games > 0


@dataclass(frozen=True, slots=True)
class CardStats:
    """仅用于展示，胜率、涨幅、评级和来源始终取自同一组样本。"""

    rate: float | None
    delta: float | None
    tier: str
    games: int
    source: str = ""

    @property
    def source_label(self) -> str:
        return {"all_band": "全分段", "global": "全英雄"}.get(self.source, "")

    @property
    def rate_text(self) -> str:
        return f"{self.rate:.1%}" if self.rate is not None else "—"

    @property
    def delta_text(self) -> str:
        return f"{self.delta:+.1%}" if self.delta is not None else "—"

    @property
    def rate_hint(self) -> str:
        metric = "全英雄加权胜率" if self.source == "global" else f"{self.source_label}平滑胜率"
        return f"{metric} · {self.games:,} 场"

    @property
    def delta_hint(self) -> str:
        if self.source == "global":
            return "全英雄相对各自基准胜率的平均变化"
        return f"相对英雄{self.source_label}基准胜率的变化"


def card_stats(rec: AugmentRecommendation) -> CardStats | None:
    if rec.games:
        return CardStats(rec.smoothed_win_rate, rec.delta_win_rate, rec.tier, rec.games)
    if has_reference(rec):
        return CardStats(rec.reference_win_rate, rec.reference_delta, rec.reference_tier,
                         rec.reference_games, rec.reference_source)
    return None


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
    if has_reference(rec):
        return "参考"
    if action == "首选":
        return "闭眼冲" if _jackpot(rec) else "就选它"
    if action == "可选":
        return "不错哟" if round(rec.delta_win_rate, 10) >= .01 else "稳稳拿"
    return "快换掉" if action == "建议重随" else MYSTERY_BADGE


def tier_text(rec: AugmentRecommendation) -> str:
    if has_reference(rec):
        return f"{rec.reference_tier} {rec.reference_tier_cn}".strip()
    return f"{rec.tier} {rec.tier_cn}".strip()


def confirm_text(rec: AugmentRecommendation, *, overlay: bool = False) -> str:
    if action_key(rec) == "首选":
        return "就它啦"
    return "选这个" if overlay else "选它"


def hud_placeholder(rec: AugmentRecommendation | None) -> str:
    return "…正在瞅卡" if rec is None else "？神秘盲盒"


def hud_mood(rec: AugmentRecommendation) -> str:
    if has_reference(rec):
        return "全分段" if rec.reference_source == "all_band" else "全英雄"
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
    if has_reference(rec):
        caption = ("本分段暂无样本，先参考本英雄全分段数据" if rec.reference_source == "all_band"
                   else "本英雄暂无专属样本，先参考全英雄数据")
        return f"{caption}（{games_text(rec.reference_games)}）~"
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


def ocr_notice(count: int, check_names: bool, total: int = 3, *, overlay: bool = False) -> str:
    if not count:
        if overlay:
            return "咦，没瞅见海克斯卡片呀~ 再试一次或去主窗口校准吧！"
        return "咦，没瞅见海克斯~ 再试一次或校准吧"
    total = max(count, total)
    if check_names:
        return f"认出 {count} / {total} 张海克斯，记得核对卡名哟~"
    return f"叮咚~ 认出 {count} / {total} 张海克斯啦！"


def recognition_feedback(matches, *, overlay=False) -> str:
    total = max(3, len(matches))
    count = sum(m.recognized for m in matches)
    check = count < total or any(m.low_confidence for m in matches)
    names = "、".join(m.name for m in matches if m.known_untracked and not m.low_confidence)
    if names:
        return f"认出 {count} / {total} 张，{names} 暂无统计" + ("，请核对卡名" if check else "")
    return "" if overlay and not check else ocr_notice(count, check, total, overlay=overlay)

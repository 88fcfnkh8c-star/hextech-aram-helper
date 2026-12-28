"""选人、海克斯和局内推荐。所有胜率与分差均使用比例，数据只从仓库读取。"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import replace
from functools import cache
from math import isfinite
from statistics import fmean

from ..config import Band, Strategy
from ..data.repository import DataRepository
from ..models import (
    AugmentRecommendation, BuildAdvice, ChampSelectAdvice, ChampSelectState,
    ChampSwapRecommendation, DatasetBundle, GlobalAugmentStat, HeroAugmentStat, LiveMatchState, Rarity,
)
from .build import build_advice, hero_tags, prefers_magic

_ROLES = ("Tank", "Fighter", "Mage", "Assassin", "Marksman", "Support")
_TIERS = ("S+", "S", "A", "B", "C", "D")
_TIER_CN = dict(zip(_TIERS, ("夯", "猛", "香", "稳", "悬", "逃")))
_MIN_GAMES = 50


def reroll_hint_text(count: int) -> str:
    number = {3: "三", 4: "四"}.get(count, "几")
    return f"这{number}张有点弱，有骰子就重随换波手气~"


REROLL_HINT = reroll_hint_text(3)


def all_reroll(choices: Sequence[AugmentRecommendation]) -> bool:
    return len(choices) >= 3 and all(c.action_label == "建议重随" for c in choices)


def smoothed_win_rate(wins: int, games: int, prior_wr: float, k: float = 300) -> float:
    """先验相当于 k 场该英雄的平均表现，零样本时直接回退到先验。"""
    if not 0 <= wins <= games or not 0 <= prior_wr <= 1 or not isfinite(k) or k < 0:
        raise ValueError("胜场、场次、先验胜率或平滑权重无效")
    return (wins + prior_wr * k) / (games + k) if games else prior_wr


def hero_tier(win_rate: float) -> str:
    return _TIERS[sum(win_rate < t for t in (0.55, 0.53, 0.50, 0.48, 0.46))]


def augment_tier(smoothed_wr: float, hero_base_wr: float) -> str:
    return _delta_tier(smoothed_wr - hero_base_wr)


def _delta_tier(delta: float) -> str:
    delta = round(delta, 10)
    return _TIERS[sum(delta < t for t in (0.05, 0.03, 0.01, -0.01, -0.03))]


def _highroll_score(stat: HeroAugmentStat, wr: float, base: float, prismatic: bool) -> float:
    """追胡只调整排序分。展示的胜率、涨幅与梯队始终使用 300 场先验。"""
    if stat.games < _MIN_GAMES:
        return min(wr, base)
    delta = round(wr - base, 10)
    if delta <= 0:
        return wr
    # 用更轻的先验估算额外上行空间，使同稀有度的高潜力卡也有机会反超。
    upside = smoothed_win_rate(stat.wins, stat.games, base, k=100) - base
    bonus = 0.01 if delta >= 0.02 else 0.0
    return wr + upside + bonus + (0.01 if prismatic else 0.0)


def _global_augments(bundle: DatasetBundle, band: Band) -> list[GlobalAugmentStat]:
    """胜率按总胜场计算，涨幅按各英雄的平滑胜率差等权平均。"""
    if band not in bundle.bands:
        raise ValueError(f"未知分段 {band!r}")
    stats = bundle.bands[band]
    games = Counter()
    wins = Counter()
    fits = defaultdict(list)
    for hid, rows in stats.hero_augments.items():
        base = stats.heroes[hid].win_rate
        for row in rows:
            if not row.games:
                continue
            aid = row.augment_id
            games[aid] += row.games
            wins[aid] += row.wins
            wr = smoothed_win_rate(row.wins, row.games, base)
            fits[aid].append((hid, wr, wr - base, row.games))

    result = []
    for aid, meta in bundle.augments.items():
        total = games[aid]
        delta = fmean(row[2] for row in fits[aid]) if total else 0.0
        # 小样本仍计入总场次与平均涨幅，仅从适配英雄展示中剔除。
        top = sorted((row for row in fits[aid] if row[3] >= _MIN_GAMES),
                     key=lambda row: (-round(row[2], 10), -row[3], row[0]))[:10]
        result.append(GlobalAugmentStat(
            augment_id=aid, name=meta.name, rarity=meta.rarity, total_games=total,
            weighted_win_rate=wins[aid] / total if total else 0.0,
            avg_delta_win_rate=delta, tier=_delta_tier(delta) if total else "",
            top_heroes=tuple(top),
        ))
    result.sort(key=lambda row: (not row.total_games, -row.avg_delta_win_rate,
                                 -row.weighted_win_rate, -row.total_games, row.augment_id))
    return result


def _composition(roles: list[tuple[str, ...]]) -> tuple[dict[str, int], dict[str, float]]:
    """双定位计入两个标签，估算伤害倾向时每名英雄仅算一次。"""
    counts = Counter(tag for tags in roles for tag in tags)
    magic = sum(prefers_magic(tags) for tags in roles)
    physical = sum(not prefers_magic(tags) and bool({"Marksman", "Fighter", "Assassin"}.intersection(tags))
                   for tags in roles)
    gaps = {}
    if roles:
        if not counts["Tank"] and not counts["Fighter"]:
            gaps["缺前排"] = 0.05
        if not counts["Marksman"] and not counts["Fighter"]:
            gaps["缺持续输出"] = 0.025
        if magic - physical >= 3:
            gaps["AP 过于集中，缺物理伤害"] = (magic - physical - 2) * 0.015
        if physical - magic >= 3:
            gaps["AD 过于集中，缺法术伤害"] = (physical - magic - 2) * 0.015
    return {key: counts[key] for key in _ROLES}, gaps


class Recommender:
    """复用调用方仓库，单次指定分段不会修改仓库的默认分段。"""

    def __init__(self, repo: DataRepository):
        self.repo = repo
        self._global_source: DatasetBundle | None = None
        self._global_cache: dict[Band, list[GlobalAugmentStat]] = {}

    def list_global_augments(
        self, band: Band | None = None, rarity: Rarity | None = None, query: str = "",
        include_event_choices: bool = False,
    ) -> list[GlobalAugmentStat]:
        """同一数据快照按分段缓存全榜，默认隐藏城邦事件选项，无样本海克斯排在末尾。"""
        band = self.repo.band if band is None else band
        bundle = self.repo.bundle
        if bundle is not self._global_source:
            self._global_cache.clear()
            self._global_source = bundle
        if band not in self._global_cache:
            self._global_cache[band] = _global_augments(bundle, band)
        term = query.strip().casefold()
        return [
            row for row in self._global_cache[band]
            if (include_event_choices or not bundle.augments[row.augment_id].is_event_choice)
            and (rarity is None or row.rarity == rarity)
            and (not term or term in row.name.casefold() or term in str(row.augment_id))
        ]

    def recommend_champ_select(self, state: ChampSelectState, band: Band | None = None) -> ChampSelectAdvice:
        current_id = state.hero_id or 0
        current = self.repo.get_hero(current_id, band)
        teammates = [hero_tags(self.repo, hid, band) for hid in state.ally_hero_ids if hid]
        roles = teammates + ([hero_tags(self.repo, current_id, band)] if current_id else [])
        composition, gaps = _composition(roles)
        bench = []
        seen = {current_id, *state.ally_hero_ids}
        for entry in state.bench:
            hid = entry.hero_id
            if not entry.available or hid in seen or hid <= 0:
                continue
            seen.add(hid)
            target = self.repo.get_hero(hid, band)
            _, after = _composition(teammates + [hero_tags(self.repo, hid, band)])
            # 比较换人前后整队的短板，防止换掉唯一前排仍被奖励。
            bonus = sum(gaps.values()) - sum(after.values())
            reasons = [f"改善阵容短板「{gap}」" for gap, cost in gaps.items() if cost > after.get(gap, 0)]
            reasons += [f"换人后需留意「{gap}」" for gap, cost in after.items() if cost > gaps.get(gap, 0)]
            delta = target.win_rate - current.win_rate if target and current else None
            if delta is not None:
                reasons.append(f"{target.name}较{current.name}胜率相差 {delta * 100:+.2f} 个百分点")
            elif target:
                reasons.append(f"{target.name}分段胜率 {target.win_rate:.2%}，当前英雄无可比数据")
            else:
                reasons.append("候补英雄暂无该分段统计，仅供阵容参考")
            # 缺失数据不参与胜率对比，也不标成最佳换人。
            score = target.win_rate + bonus if target else 0.0
            score_delta = score - current.win_rate if current and target else 0.0
            action = "留着"
            if score_delta > 0 and delta is not None:
                action = "可补" if delta < 0 else "必换"
            bench.append(ChampSwapRecommendation(
                current_hero_id=current_id, target_hero_id=hid, score=score,
                score_delta=score_delta, action_label=action,
                current_win_rate=current.win_rate if current else None,
                target_win_rate=target.win_rate if target else None, delta_win_rate=delta,
                current_tier=hero_tier(current.win_rate) if current else "",
                target_tier=hero_tier(target.win_rate) if target else "",
                reasons=tuple(reasons),
            ))
        bench.sort(key=lambda row: row.score, reverse=True)
        return ChampSelectAdvice(composition, tuple(gaps), bench, [row for row in bench if row.score_delta > 0])

    def _add_references(self, choices: list[AugmentRecommendation], hero_id: int, band: Band) -> None:
        """排序后只为缺样本的已收录卡补展示数据，优先采用该英雄全分段的平滑胜率。"""
        missing = {row.augment_id: i for i, row in enumerate(choices)
                   if not row.games and self.repo.get_augment(row.augment_id)}
        if not missing:
            return
        if band != "all" and (hero := self.repo.get_hero(hero_id, "all")):
            for stat in self.repo.get_hero_augments(hero_id, "all"):
                if not stat.games or stat.augment_id not in missing:
                    continue
                index = missing.pop(stat.augment_id)
                wr = smoothed_win_rate(stat.wins, stat.games, hero.win_rate)
                tier = augment_tier(wr, hero.win_rate)
                choices[index] = replace(
                    choices[index], reference_source="all_band", reference_games=stat.games,
                    reference_win_rate=wr, reference_delta=wr - hero.win_rate,
                    reference_tier=tier, reference_tier_cn=_TIER_CN[tier],
                )
        if missing:
            for row in self.list_global_augments(band="all", include_event_choices=True):
                if not row.total_games or row.augment_id not in missing:
                    continue
                index = missing[row.augment_id]
                choices[index] = replace(
                    choices[index], reference_source="global", reference_games=row.total_games,
                    reference_win_rate=row.weighted_win_rate, reference_delta=row.avg_delta_win_rate,
                    reference_tier=row.tier, reference_tier_cn=_TIER_CN[row.tier],
                )

    def recommend_augments(
        self, hero_id: int, candidate_ids: Iterable[int], picked_ids: Iterable[int] = (),
        band: Band | None = None, strategy: Strategy = "balanced", *, expected_count: int | None = None,
    ) -> list[AugmentRecommendation]:
        if strategy not in ("balanced", "highroll"):
            raise ValueError(f"未知推荐策略 {strategy!r}")
        band = self.repo.band if band is None else band
        hero = self.repo.get_hero(hero_id, band)
        base = hero.win_rate if hero else 0.5
        stats = {s.augment_id: s for s in self.repo.get_hero_augments(hero_id, band)}
        picked = set(picked_ids)
        choices = []
        for aid in dict.fromkeys(candidate_ids):
            if aid in picked or aid <= 0:
                continue
            stat = stats.get(aid)
            games = stat.games if stat else 0
            raw = stat.win_rate if stat and games else None
            wr = smoothed_win_rate(stat.wins if stat else 0, games, base)
            delta = wr - base
            low = stat is None or games == 0 or stat.low_sample
            linked = tuple(self.repo.get_augment_items(hero_id, aid))
            meta = self.repo.get_augment(aid)
            name = meta.name if meta else f"海克斯 {aid}"
            score = 0.0
            tier = ""
            action = "暂无样本"
            if stat is None or not games:
                reasons = [f"「{name}」和这位英雄的搭配还是个谜！本分段暂无样本，先不评级~"]
            else:
                tier = augment_tier(wr, base)
                action = "建议重随" if round(delta, 10) <= -0.025 or tier == "D" else "可选"
                score = wr
                reasons = [
                    f"「{name}」陪这位英雄打了 {games:,} 场大乱斗！",
                    f"原始胜率 {raw:.2%} · 平滑胜率 {wr:.2%}",
                    f"平滑胜率相对英雄基准 {base:.2%} 变化 {delta * 100:+.2f} 个百分点",
                ]
                if strategy == "highroll":
                    prismatic = meta is not None and meta.rarity == "prismatic"
                    score = _highroll_score(stat, wr, base, prismatic)
                    if games < _MIN_GAMES:
                        reasons.append(f"还没打满 {_MIN_GAMES} 场，追胡排序分先按英雄基准封顶~")
                    elif score > wr:
                        reasons.append("胜率有涨，追胡加分！" + ("棱彩卡还有额外加分哟~" if prismatic else ""))
                if low:
                    reasons.append("样本还少，胜率容易忽上忽下，先当参考哟~")
            if linked:
                reasons.append("联动装备来助阵啦！试试" + "、".join(ref.name for ref in linked))
            choices.append(AugmentRecommendation(
                augment_id=aid, score=score, reasons=tuple(reasons), stat=stat,
                raw_win_rate=raw, smoothed_win_rate=wr, delta_win_rate=delta, games=games,
                low_sample=low, tier=tier, tier_cn=_TIER_CN.get(tier, ""),
                linked_items=linked, action_label=action, strategy=strategy,
            ))
        choices.sort(key=lambda choice: (choice.score, choice.games), reverse=True)
        if choices and choices[0].games:
            best = choices[0]
            action = "首选" if round(best.delta_win_rate, 10) >= -0.015 else best.action_label
            reasons = best.reasons
            if all_reroll(choices) and (expected_count is None or len(choices) == expected_count):
                reasons = (reroll_hint_text(len(choices)), *reasons)
            choices[0] = replace(best, is_best=True, action_label=action, reasons=reasons)
        self._add_references(choices, hero_id, band)
        return choices

    def recommend_live_build(
        self, match: LiveMatchState, band: Band | None = None, *, route_index: int | None = None,
    ) -> BuildAdvice:
        return build_advice(self.repo, match, band, route_index=route_index)


@cache
def _default_engine() -> Recommender:
    return Recommender(DataRepository())


def recommend_champ_select(state: ChampSelectState, band: Band | None = None) -> ChampSelectAdvice:
    return _default_engine().recommend_champ_select(state, band)


def recommend_augments(
    hero_id: int, candidate_ids: Iterable[int], picked_ids: Iterable[int] = (), band: Band | None = None,
    strategy: Strategy = "balanced", *, expected_count: int | None = None,
) -> list[AugmentRecommendation]:
    return _default_engine().recommend_augments(
        hero_id, candidate_ids, picked_ids, band, strategy, expected_count=expected_count,
    )


def recommend_live_build(
    match: LiveMatchState, band: Band | None = None, *, route_index: int | None = None,
) -> BuildAdvice:
    return _default_engine().recommend_live_build(match, band, route_index=route_index)

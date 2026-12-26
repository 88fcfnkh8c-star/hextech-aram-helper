"""推荐按真实离线表验证。只有控制小样本对比时替换单个英雄的统计。"""

from dataclasses import replace

import pytest

from hextech_aram.config import BANDS
from hextech_aram.data.repository import DataRepository
from hextech_aram.engine import DemoSimulator, Recommender, augment_tier, hero_tier, smoothed_win_rate
from hextech_aram.models import (
    AugmentRecommendation, BenchChampionInfo, BuildAdvice, ChampSelectState, ChampSwapRecommendation,
    HeroAugmentStat, LiveMatchState, LivePlayerState,
)
from hextech_aram.storage import MatchStore


@pytest.fixture(scope="module")
def repo():
    return DataRepository(offline=True)


def test_stage_one_positional_constructors():
    assert ChampSelectState().bench == ()
    player = LivePlayerState(22, 15, (3031,), (3081,), 7, 3, 11)
    assert not player.is_dead and player.respawn_timer == 0
    assert LiveMatchState(player, 900, (), (), (1001,)).game_mode == ""
    assert not AugmentRecommendation(1001, 0.5, (), None).is_best
    assert ChampSwapRecommendation(1, 22, 0.05, ()).delta_win_rate is None
    assert BuildAdvice(1, (), (), ()).next_item is None


def test_smoothing_and_tier_boundaries():
    assert smoothed_win_rate(0, 0, 0.47) == 0.47
    assert smoothed_win_rate(1, 1, 0.5) == pytest.approx(151 / 301)
    assert smoothed_win_rate(60, 100, 0.5, k=100) == pytest.approx(0.55)
    assert smoothed_win_rate(60, 100, 0.5, k=0) == 0.6
    with pytest.raises(ValueError):
        smoothed_win_rate(3, 2, 0.5)
    tiers = ["S+", "S", "A", "B", "C", "D"]
    assert [hero_tier(v) for v in (0.55, 0.53, 0.50, 0.48, 0.46, 0.44)] == tiers
    assert [augment_tier(v, 0.5) for v in (0.55, 0.53, 0.51, 0.49, 0.47, 0.45)] == tiers


def test_small_sample_perfect_record_loses_to_reliable_gain(repo, monkeypatch):
    rows = [
        HeroAugmentStat(2, 2, 1.0, True, 1, 1001),
        HeroAugmentStat(5000, 2700, 0.54, False, 1, 1002),
    ]
    monkeypatch.setitem(repo.bundle.bands["all"].hero_augments, 1, rows)
    best, low = Recommender(repo).recommend_augments(1, [1001, 1002])
    assert best.is_best and best.augment_id == 1002 and best.games == 5000 and not best.low_sample
    assert low.raw_win_rate == 1 and low.low_sample and not low.is_best
    assert best.score > low.score and "样本" in "".join(low.reasons)
    assert low.smoothed_win_rate == smoothed_win_rate(2, 2, repo.get_hero(1).win_rate)


def test_augments_band_links_picks_and_no_data(repo):
    engine = Recommender(repo)
    choices = engine.recommend_augments(1, [3081, 1048, 3055], band="high")
    assert len(choices) == 3 and [c.is_best for c in choices] == [True, False, False]
    assert all(a.score >= b.score for a, b in zip(choices, choices[1:]))
    destiny = next(c for c in choices if c.augment_id == 3081)
    stat = next(s for s in repo.get_hero_augments(1, "high") if s.augment_id == 3081)
    base = repo.get_hero(1, "high").win_rate
    assert destiny.stat == stat and destiny.games == stat.games
    assert destiny.raw_win_rate == stat.win_rate
    assert destiny.delta_win_rate == pytest.approx(smoothed_win_rate(stat.wins, stat.games, base) - base)
    assert destiny.tier == augment_tier(destiny.smoothed_win_rate, base)
    assert destiny.linked_items == tuple(repo.get_augment_items(1, 3081))
    assert "风暴狂涌" in "".join(destiny.reasons)
    assert repo.band == "all"
    kept, unknown = engine.recommend_augments(1, [3081, 3081, 1048, 99999], picked_ids=[1048])
    assert kept.augment_id == 3081 and unknown.games == 0 and unknown.raw_win_rate is None
    assert unknown.low_sample and not unknown.is_best and not unknown.tier
    assert engine.recommend_augments(1, []) == []


def test_selection_assesses_replacement_instead_of_adding_sixth_hero(repo):
    engine = Recommender(repo)
    state = ChampSelectState(
        1, (99, 25, 30, 63),
        tuple(BenchChampionInfo(hid) for hid in (36, 22, 103, 36, 1, 25, 266)) + (BenchChampionInfo(157, False),),
    )
    result = engine.recommend_champ_select(state)
    assert result.composition == dict(Tank=0, Fighter=0, Mage=5, Assassin=0, Marksman=0, Support=4)
    assert {"缺前排", "缺持续输出"} <= set(result.weaknesses)
    assert "AP" in "".join(result.weaknesses)
    assert [entry.target_hero_id for entry in result.bench] == [36, 103, 22, 266]
    best = result.swaps[0]
    assert best.target_hero_id == 36 and best.current_hero_id == 1
    assert best.delta_win_rate == pytest.approx(repo.get_hero(36).win_rate - repo.get_hero(1).win_rate)
    assert best.score_delta > best.delta_win_rate and "前排" in "".join(best.reasons)
    assert best.current_tier == hero_tier(best.current_win_rate)
    assert best.target_tier == hero_tier(best.target_win_rate)
    assert result.bench[-1].target_win_rate is None
    reverse = engine.recommend_champ_select(replace(state, hero_id=36, bench=(BenchChampionInfo(103),)))
    assert reverse.bench[0].delta_win_rate > 0 > reverse.bench[0].score_delta
    assert not reverse.swaps
    ad = engine.recommend_champ_select(ChampSelectState(22, (51, 222, 119, 104)))
    assert "AD" in "".join(ad.weaknesses) and ad.composition["Marksman"] == 5
    assert engine.recommend_champ_select(ChampSelectState()).bench == []


def test_live_threats_linked_items_and_core_progress(repo):
    engine = Recommender(repo)
    match = LiveMatchState(
        LivePlayerState(1, item_ids=(3118, 3116), augment_ids=(3081,)),
        enemies=(
            LivePlayerState(36, item_ids=(3065, 3084)), LivePlayerState(223, item_ids=(3083,)),
            LivePlayerState(99), LivePlayerState(63), LivePlayerState(22, item_ids=(3089, 3072, 3153)),
        ),
    )
    advice = engine.recommend_live_build(match, "mid")
    assert advice.threats.magic == 3 and advice.threats.frontline == 2
    assert advice.threats.healing == 2 and advice.threats.physical >= 1
    assert "法术" in advice.threat_summary and "治疗" in advice.threat_summary
    assert advice.core_items == (3118, 3116, 6653) and advice.completed_items == (3118, 3116)
    assert advice.next_item == 6653 and "2/3" in "".join(advice.reasons)
    assert advice.spell_combo == repo.get_hero_spells(1, "mid")[0]
    assert {3102, 3135, 3165, 4646} <= set(advice.optional_items)
    assert not set(advice.optional_items).intersection(advice.core_items)
    assert all("CriticalStrike" not in repo.get_item(i).types for i in advice.core_items + advice.optional_items)
    player = replace(match.player, item_ids=(*advice.core_items, 3102, 4646))
    done = engine.recommend_live_build(replace(match, player=player))
    assert done.next_item is None and done.completed_items == done.core_items
    assert not set(done.optional_items).intersection(player.item_ids)
    evolved = engine.recommend_live_build(LiveMatchState(LivePlayerState(13, item_ids=(6657, 3040))))
    assert evolved.completed_items == (6657, 3003) and evolved.next_item != 3003


@pytest.mark.parametrize("hero_id", [17, 22, 21, 55], ids=["Teemo", "Ashe", "MissFortune", "Katarina"])
def test_purchased_core_route_outranks_role_tags(repo, hero_id):
    engine = Recommender(repo)
    first = repo.get_core_builds(hero_id)[0].items
    player = LivePlayerState(hero_id, item_ids=first[:2])
    partial = engine.recommend_live_build(LiveMatchState(player))
    assert set(partial.completed_items) == set(first[:2])
    assert partial.next_item and "2/3" in partial.reasons[1]
    done = engine.recommend_live_build(LiveMatchState(replace(player, item_ids=first)))
    assert done.completed_items == done.core_items == first
    assert done.next_item is None and "3/3" in done.reasons[1]


def test_marksman_uses_physical_options_and_does_not_duplicate_penetration(repo):
    match = DemoSimulator(repo, seed=90).live_match(22, "重坦", (3081,))
    engine = Recommender(repo)
    advice = engine.recommend_live_build(match)
    assert 3153 in advice.optional_items and 4005 not in advice.optional_items
    for iid in advice.core_items + advice.optional_items:
        types = repo.get_item(iid).types
        assert "SpellDamage" not in types or "Damage" in types
    # 已有多米尼克领主的致意，补重伤时避免重复购买轻语系列。
    player = replace(match.player, item_ids=(3036,))
    enemies = (LivePlayerState(36),) + match.enemies[1:]
    advice = engine.recommend_live_build(replace(match, player=player, enemies=enemies))
    assert 6609 in advice.optional_items and 3033 not in advice.optional_items
    physical = tuple(LivePlayerState(hid) for hid in (22, 51, 119, 104, 222))
    against_ad = engine.recommend_live_build(LiveMatchState(LivePlayerState(1), enemies=physical))
    assert against_ad.threats.physical == 5 and 3157 in against_ad.optional_items


@pytest.mark.parametrize("band", BANDS)
def test_demo_for_all_offline_heroes_and_rarities(repo, band, monkeypatch):
    monkeypatch.setattr(repo, "band", band)
    demo = DemoSimulator(repo, seed=76)
    engine = Recommender(repo)
    for hero in repo.list_heroes():
        advice = engine.recommend_live_build(LiveMatchState(LivePlayerState(hero.hero_id)))
        assert len(set(advice.core_items)) == 3
        for label, rarity in [("棱彩", "prismatic"), ("黄金", "gold"), ("白银", "silver"), ("随机", None)]:
            cards = demo.augment_choices(hero.hero_id, label)
            assert len(set(cards)) == 3
            kinds = {repo.get_augment(aid).rarity for aid in cards}
            assert len(kinds) == 1 and (not rarity or kinds == {rarity})
            ranked = engine.recommend_augments(hero.hero_id, cards)
            assert all(c.stat and c.games for c in ranked)
            assert ranked[0].score > ranked[-1].score


def test_demo_lifecycle_and_storage(repo):
    demo = DemoSimulator(repo, seed=42)
    engine = Recommender(repo)
    state = demo.champ_select()
    assert len(state.ally_hero_ids) == 4 and len(state.bench) == 5 and state.rerolls > 0
    assert len({state.hero_id, *state.ally_hero_ids, *(b.hero_id for b in state.bench)}) == 10
    assert engine.recommend_champ_select(state).swaps
    for scenario, field in [("重AP", "magic"), ("重坦", "frontline"), ("高治疗", "healing"), ("混合", "magic")]:
        match = demo.live_match(state.hero_id, scenario)
        players = (match.player, *match.allies, *match.enemies)
        assert len(match.allies) == 4 and len(match.enemies) == 5
        assert len({p.hero_id for p in players}) == 10 and match.elapsed_seconds > 0
        assert all(p.level > 1 and p.item_ids and p.kills and p.assists for p in players)
        assert any(p.is_dead and p.respawn_timer > 0 for p in players)
        assert all(repo.get_item(i) for p in players for i in p.item_ids)
        advice = engine.recommend_live_build(match)
        assert getattr(advice.threats, field) >= 3
        assert len(advice.completed_items) == 2 and advice.next_item
    result = demo.end_of_game(match, won=False)
    assert result.player == match.player and not result.won and result.patch == repo.meta.patch
    with MatchStore(":memory:") as store:
        store.upsert_match(result)
        assert store.list_matches() == [result]

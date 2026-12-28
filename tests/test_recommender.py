"""用离线表验证推荐，并用可手算的统计验证排序、分界值和聚合。"""

from dataclasses import replace

import pytest

from hextech_aram.config import BANDS
from hextech_aram.data.repository import DataRepository
from hextech_aram.engine import DemoSimulator, Recommender, augment_tier, hero_tier, recommender, smoothed_win_rate
from hextech_aram.engine.recommender import REROLL_HINT, all_reroll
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


@pytest.fixture
def controlled_engine(repo, monkeypatch):
    band = repo.bundle.bands["all"]
    monkeypatch.setitem(band.heroes, 1, replace(band.heroes[1], win_rate=0.5))
    # 两张黄金卡分别有 +3 和 +2.5 个百分点的平滑涨幅。
    samples = [
        (1002, 2700, 1440), (1005, 100, 60), (1001, 100, 60), (1004, 49, 49),
        (1013, 700, 335), (1020, 700, 334), (1029, 700, 325),
        (1036, 700, 324), (1038, 700, 300), (1041, 0, 0),
        (1007, 50, 32), (1022, 50, 31), (1048, 700, 350),
    ]
    rows = [HeroAugmentStat(games, wins, wins / games if games else 0, games < 50, 1, aid)
            for aid, games, wins in samples]
    monkeypatch.setitem(band.hero_augments, 1, rows)
    return Recommender(repo)


def test_strategy_changes_ranking_without_changing_displayed_stats(controlled_engine):
    recommend = controlled_engine.recommend_augments
    steady, upside = recommend(1, [1002, 1005])
    assert steady.augment_id == 1002 and steady.strategy == "balanced"
    assert steady.action_label == "首选" and steady.tier_cn == "猛"
    assert upside.action_label == "可选" and upside.tier_cn == "香"
    chased = recommend(1, [1002, 1005], strategy="highroll")
    assert [row.augment_id for row in chased] == [1005, 1002]
    assert all(row.strategy == "highroll" and row.score > row.smoothed_win_rate for row in chased)
    assert chased[0].smoothed_win_rate == upside.smoothed_win_rate
    assert chased[0].action_label == "首选" and chased[1].action_label == "可选"
    prism, gold, low = recommend(1, [1005, 1004, 1001], strategy="highroll")
    assert prism.augment_id == 1001 and prism.score > gold.score
    assert prism.delta_win_rate == gold.delta_win_rate
    assert low.games == 49 and low.score <= 0.5 and not low.is_best
    assert "棱彩" in "".join(prism.reasons) and "棱彩" not in "".join(gold.reasons)
    assert "50 场" in "".join(low.reasons) and "基准封顶" in "".join(low.reasons)
    exact, below = recommend(1, [1007, 1022], strategy="highroll")
    assert exact.delta_win_rate == pytest.approx(0.02)
    assert exact.score == pytest.approx(exact.smoothed_win_rate + 7 / 150 + 0.01)
    assert below.score == pytest.approx(below.smoothed_win_rate + 6 / 150)
    with pytest.raises(ValueError, match="策略"):
        recommend(1, [1001], strategy="unknown")


def test_augment_reasons_preserve_displayed_stats_and_tiers(controlled_engine):
    rows = controlled_engine.recommend_augments(1, [1004, 1002, 1005, 1048, 1036, 1038])
    assert [(r.tier, r.tier_cn) for r in rows] == [
        ("S+", "夯"), ("S", "猛"), ("A", "香"), ("B", "稳"), ("C", "悬"), ("D", "逃"),
    ]
    steady = "\n".join(rows[1].reasons)
    assert all(part in steady for part in (
        "尖端发明家", "2,700 场大乱斗", "原始胜率 53.33%", "平滑胜率 53.00%",
        "英雄基准 50.00%", "+3.00 个百分点",
    ))
    assert "-5.00 个百分点" in "".join(rows[-1].reasons)


def test_action_thresholds_and_all_weak(controlled_engine):
    recommend = controlled_engine.recommend_augments
    best, ok, bad = recommend(1, [1013, 1020, 1029])
    assert [row.action_label for row in (best, ok, bad)] == ["首选", "可选", "建议重随"]
    assert best.delta_win_rate == pytest.approx(-0.015)
    assert bad.delta_win_rate == pytest.approx(-0.025)
    assert recommend(1, [1020])[0].action_label == "可选"
    weak = recommend(1, [1038, 1029, 1036])
    assert all(row.action_label == "建议重随" for row in weak)
    assert all_reroll(weak) and not all_reroll(weak[:2]) and not all_reroll([best, ok, bad])
    assert weak[0].reasons[0] == REROLL_HINT == "这三张有点弱，有骰子就重随换波手气~"
    assert all(REROLL_HINT not in row.reasons for row in (best, *weak[1:]))
    assert weak[-1].tier == "D" and weak[-1].tier_cn == "逃"
    empty = recommend(1, [1041, 99999])
    assert all(row.action_label == "暂无样本" and not row.tier_cn and not row.is_best for row in empty)
    assert all("暂无样本" in row.reasons[0] and "%" not in "".join(row.reasons) for row in empty)


def test_partial_four_card_offer_omits_only_the_group_reroll_reason(controlled_engine, monkeypatch):
    monkeypatch.setattr(recommender, "_default_engine", lambda: controlled_engine)
    ids = [1038, 1029, 1036]
    complete = controlled_engine.recommend_augments(1, ids, expected_count=3)
    assert complete[0].reasons[0] == REROLL_HINT
    partial = recommender.recommend_augments(1, ids, expected_count=4)
    assert all_reroll(partial)
    assert partial[0] == replace(complete[0], reasons=complete[0].reasons[1:])
    assert partial[1:] == complete[1:]


def test_four_card_reroll_requires_every_card_to_be_weak(controlled_engine, monkeypatch):
    stats = controlled_engine.repo.bundle.bands["all"].hero_augments
    fourth = HeroAugmentStat(700, 280, .4, False, 1, 3081)
    monkeypatch.setitem(stats, 1, [*stats[1], fourth])
    recommend = controlled_engine.recommend_augments
    weak = recommend(1, [1038, 1029, 1036, 3081])
    assert len(weak) == 4 and all_reroll(weak)
    assert weak[0].reasons[0] == "这四张有点弱，有骰子就重随换波手气~"
    assert all("换波手气" not in "".join(row.reasons) for row in weak[1:])
    for fourth_id in (1002, 99999):
        mixed = recommend(1, [1038, 1029, 1036, fourth_id])
        assert not all_reroll(mixed) and "换波手气" not in "".join(mixed[0].reasons)


def test_missing_band_prefers_same_hero_all_band_and_its_baseline(repo, monkeypatch):
    full, high = repo.bundle.bands["all"], repo.bundle.bands["high"]
    monkeypatch.setitem(full.heroes, 50, replace(full.heroes[50], win_rate=.4))
    monkeypatch.setitem(high.heroes, 50, replace(high.heroes[50], win_rate=.6))
    monkeypatch.setitem(full.hero_augments, 50, [HeroAugmentStat(700, 320, 320 / 700, False, 50, 1001)])
    monkeypatch.setitem(high.hero_augments, 50, [
        HeroAugmentStat(0, 0, 0., True, 50, 1001), HeroAugmentStat(100, 40, .4, False, 50, 1002),
    ])
    engine = Recommender(repo)
    monkeypatch.setattr(engine, "list_global_augments", lambda **_: pytest.fail("已有英雄统计，无需查全榜"))
    direct, missing = engine.recommend_augments(50, [1001, 1002], band="high")
    assert repo.band == "all"
    assert direct.games == 100 and direct.is_best and not direct.reference_source
    assert missing.reference_source == "all_band" and missing.reference_games == 700
    assert missing.reference_win_rate == pytest.approx(.44)
    assert missing.reference_delta == pytest.approx(.04)
    assert (missing.reference_tier, missing.reference_tier_cn) == ("S", "猛")
    assert missing.smoothed_win_rate == .6 and missing.delta_win_rate == 0
    assert not missing.games and not missing.score and not missing.is_best
    assert missing.action_label == "暂无样本" and "%" not in "".join(missing.reasons)
    monkeypatch.setattr(repo, "band", "high")
    monkeypatch.setitem(high.hero_augments, 50, [])
    implicit, = engine.recommend_augments(50, [1001])
    assert implicit == replace(missing, stat=None)
    assert repo.band == "high"


@pytest.mark.parametrize("band", ["all", "high"])
def test_quickstep_global_reference_on_swain_never_supplies_a_score(repo, monkeypatch, band):
    # 精简离线样本缺少快步对局。构造两个有样本的英雄，检验加权胜率和等权平滑涨幅。
    assert repo.get_augment(2064).name == "快步" and repo.get_hero(50).en_key == "Swain"
    stats = repo.bundle.bands["all"]
    heroes = {hid: replace(stats.heroes[hid], win_rate=base)
              for hid, base in ((1, .4), (22, .6), (50, .5))}
    samples = {
        1: [HeroAugmentStat(700, 350, .5, False, 1, 2064), HeroAugmentStat(100, 40, .4, False, 1, 3173)],
        22: [HeroAugmentStat(300, 156, .52, False, 22, 2064)],
        50: [HeroAugmentStat(0, 0, 0., True, 50, 2064)],
    }
    monkeypatch.setitem(repo.bundle.bands, "all", replace(stats, heroes=heroes, hero_augments=samples))
    monkeypatch.setitem(repo.bundle.bands["high"].hero_augments, 50, [])
    engine = Recommender(repo)
    quickstep, event, empty, unknown = engine.recommend_augments(
        50, [2064, 3173, 1048, 99999], band=band, strategy="highroll",
    )
    assert quickstep.reference_source == "global" and quickstep.reference_games == 1000
    assert quickstep.reference_win_rate == pytest.approx(506 / 1000)
    assert quickstep.reference_delta == pytest.approx((.07 - .04) / 2)
    assert (quickstep.reference_tier, quickstep.reference_tier_cn) == ("A", "香")
    assert event.reference_source == "global" and event.reference_games == 100
    assert event.reference_delta == pytest.approx(0)
    for row in (empty, unknown):
        assert row.reference_win_rate is None and row.reference_delta is None
        assert row.reference_games == 0 and not row.reference_source
        assert not row.reference_tier and not row.reference_tier_cn
    for row in (quickstep, event, empty, unknown):
        assert row.games == row.score == row.delta_win_rate == 0 and row.raw_win_rate is None
        assert row.action_label == "暂无样本" and not row.is_best and row.low_sample
        assert not row.tier and not row.tier_cn and "%" not in "".join(row.reasons)


def test_global_augment_aggregation_and_top_ten(repo, monkeypatch):
    # 两个不同基准的英雄同为 +5 个百分点，第三名起依次为 +3.9 到 +3 个百分点。
    data = [(0.4, 700, 330), (0.6, 300, 210)]
    data.extend((0.5, 700, wins) for wins in range(389, 379, -1))
    data.extend([(0.5, 49, 49), (0.5, 0, 0)])
    heroes, stats = {}, {}
    for hid, (base, games, wins) in enumerate(data, 1):
        heroes[hid] = replace(repo.get_hero(1), hero_id=hid, win_rate=base)
        stats[hid] = [HeroAugmentStat(games, wins, wins / games if games else 0, games < 50, hid, 1002)]
    band = replace(repo.bundle.bands["all"], heroes=heroes, hero_augments=stats)
    monkeypatch.setitem(repo.bundle.bands, "all", band)
    engine = Recommender(repo)
    board = engine.list_global_augments()
    first = board[0]
    assert len(board) == sum(not a.is_event_choice for a in repo.get_all_augments())
    assert first.augment_id == 1002 and first.name == "尖端发明家" and first.rarity == "gold"
    assert first.total_games == 8049
    assert first.weighted_win_rate == pytest.approx((330 + 210 + 3845 + 49) / 8049)
    assert first.avg_delta_win_rate == pytest.approx((0.1 + 0.345 + 24.5 / 349) / 13)
    assert first.tier == "S"
    assert [entry[0] for entry in first.top_heroes] == list(range(1, 11))
    assert first.top_heroes[0] == pytest.approx((1, 0.45, 0.05, 700))
    assert first.top_heroes[1] == pytest.approx((2, 0.65, 0.05, 300))
    assert all(not row.total_games and not row.tier and not row.top_heroes for row in board[1:])
    assert engine.list_global_augments(rarity="silver", query="1002") == []
    assert engine.list_global_augments(rarity="gold", query=" 发明 ") == [first]


def test_global_cache_per_band_refreshes_on_new_snapshot(repo, monkeypatch):
    engine = Recommender(repo)
    board = engine.list_global_augments()
    first = board[0]
    board.clear()
    high = engine.list_global_augments("high")
    assert repo.band == "all" and engine.list_global_augments()[0] is first
    monkeypatch.setattr(repo, "band", "high")
    assert engine.list_global_augments()[0] is high[0]
    assert high[0] is not first
    monkeypatch.setattr(repo, "snapshot", replace(repo.snapshot, bundle=replace(repo.bundle)))
    assert engine.list_global_augments("all")[0] is not first
    with pytest.raises(ValueError, match="分段"):
        engine.list_global_augments("unknown")


def test_global_board_filters_events_without_losing_cached_stats(repo):
    engine = Recommender(repo)
    normal = engine.list_global_augments()
    full = engine.list_global_augments(include_event_choices=True)
    events = {3170, 3171, 3172, 3173}
    assert len(full) == len(repo.bundle.augments) == 238
    assert {row.augment_id for row in full} == set(repo.bundle.augments)
    assert len(normal) == 234
    assert normal == [row for row in full if row.augment_id not in events]
    assert engine.list_global_augments()[0] is normal[0]
    assert engine.list_global_augments(rarity="gold", query="厄运") == []
    doom, = engine.list_global_augments(rarity="gold", query="3173", include_event_choices=True)
    assert doom.name == "厄运"


def test_demo_excludes_events_but_real_offers_keep_their_stats(repo, monkeypatch, event_gold_rows):
    monkeypatch.setitem(repo.bundle.bands["all"].hero_augments, 1, event_gold_rows(1))
    demo = DemoSimulator(repo, seed=42)
    # 排除一张后仅剩三张普通金卡。若事件卡混入，高胜率组一定抽到事件卡。
    assert set(demo.augment_choices(1, "gold", excluded=(1020,))) == {1002, 1005, 1013}
    with pytest.raises(ValueError, match="不足三张"):
        demo.augment_choices(1, "gold", excluded=(1020, 1013))
    assert demo.live_match(1).player.augment_ids == (1002, 1005)

    ranked = Recommender(repo).recommend_augments(1, [3170, 3171, 3172])
    assert {r.augment_id for r in ranked} == {3170, 3171, 3172}
    assert ranked[0].is_best and all(r.games == 9000 and r.score > 0 for r in ranked)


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
    linked = "、".join(ref.name for ref in destiny.linked_items)
    assert "风暴狂涌" in linked and linked in "".join(destiny.reasons)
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
    assert best.action_label == "必换" and result.bench[-1].action_label == "留着"
    patch = engine.recommend_champ_select(replace(state, bench=(BenchChampionInfo(126),)))
    assert patch.swaps[0].action_label == "可补"
    assert best.target_hero_id == 36 and best.current_hero_id == 1
    assert best.delta_win_rate == pytest.approx(repo.get_hero(36).win_rate - repo.get_hero(1).win_rate)
    assert best.score_delta > best.delta_win_rate and "前排" in "".join(best.reasons)
    assert best.current_tier == hero_tier(best.current_win_rate)
    assert best.target_tier == hero_tier(best.target_win_rate)
    assert result.bench[-1].target_win_rate is None
    reverse = engine.recommend_champ_select(replace(state, hero_id=36, bench=(BenchChampionInfo(103),)))
    assert reverse.bench[0].delta_win_rate > 0 > reverse.bench[0].score_delta
    assert reverse.bench[0].action_label == "留着"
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
            assert not any(repo.get_augment(aid).is_event_choice for aid in cards)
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

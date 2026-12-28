"""多路线只使用固定的离线样本，不读取玩家缓存或实时对局。"""

from dataclasses import replace

import pytest

from hextech_aram.data.repository import DataRepository
from hextech_aram.engine import Recommender
from hextech_aram.engine.build import build_advice
from hextech_aram.models import BuildRoute, LiveMatchState, LivePlayerState


@pytest.fixture(scope="module")
def repo():
    return DataRepository(offline=True)


def test_routes_keep_source_order_and_stats_for_every_offline_hero(repo):
    engine = Recommender(repo)
    for hero in repo.list_heroes():
        hid = hero.hero_id
        match = LiveMatchState(LivePlayerState(hid))
        rows = repo.get_core_builds(hid)
        advice = engine.recommend_live_build(match)
        assert len(rows) == len({route.label for route in advice.routes}) == len(advice.routes) == 3
        for i, (row, route) in enumerate(zip(rows, advice.routes, strict=True)):
            assert 2 <= len(route.label) <= 6 and not route.label.startswith("方案")
            assert route == BuildRoute(i, route.label, row.items, row.win_rate, row.pick_rate, row.games,
                                       i == advice.selected_route_index, ordered=row.ordered)
            selected = engine.recommend_live_build(match, route_index=i)
            assert selected.routes == advice.routes and selected.selected_route_index == i
            assert selected.core_items == row.items and selected.next_item == row.items[0]
            assert set(row.items).isdisjoint(selected.optional_items)


def test_manual_ap_ashe_changes_progress_counters_and_reasons(repo):
    engine = Recommender(repo)
    match = LiveMatchState(
        LivePlayerState(22, item_ids=(3032, 3085), augment_ids=(3081,)),
        enemies=(LivePlayerState(36), LivePlayerState(54)),
    )
    auto = engine.recommend_live_build(match, "mid")
    assert [r.label for r in auto.routes] == ["法强消耗", "大招急速", "暴击攻速"]
    assert auto.selected_route_index == 2 and auto.completed_items == (3032, 3085)
    assert auto.next_item == 3031 and {3153, 3033} <= set(auto.optional_items)
    assert "2/3，下一件建议无尽之刃" in auto.reasons[1]
    ap = engine.recommend_live_build(match, "mid", route_index=0)
    assert ap.routes == auto.routes and ap.routes[2].is_recommended
    assert ap.selected_route_index == 0 and ap.completed_items == ()
    assert ap.next_item == 3118 and {3165, 3135, 6653} <= set(ap.optional_items)
    assert "0/3，下一件建议残疫" in ap.reasons[1]
    assert "法术穿透" in "".join(ap.reasons) and "破败" not in "".join(ap.reasons)
    assert ap.threats == auto.threats and ap.spell_combo == auto.spell_combo
    for invalid in (None, -1, 3, False, 1.0):
        assert engine.recommend_live_build(match, "mid", route_index=invalid) == auto


@pytest.mark.parametrize(("items", "magic"), [
    ((3115, 2510, 4645), True),   # 格温的纳什之牙、黄昏与黎明、影焰
    ((3115, 2510, 6672), True),   # 两件法强、一件攻击力
    ((3115, 3124, 6672), False),  # 羊刀同时带法强、攻击力，平局仍走物理特效
    ((6672, 3124, 3078), False),
])
def test_on_hit_counters_follow_dominant_damage_type(repo, monkeypatch, items, magic):
    route = replace(repo.get_core_builds(1)[0], hero_id=887, items=items)
    monkeypatch.setitem(repo.bundle.core_builds, 887, [route])
    match = LiveMatchState(
        LivePlayerState(887),
        enemies=(LivePlayerState(36), LivePlayerState(54), LivePlayerState(1)),
    )
    advice = build_advice(repo, match, None)
    assert advice.core_items == items
    ap, ad = {3102, 3165, 3135}, {3156, 3033, 3153}
    expected, excluded = (ap, ad) if magic else (ad, ap)
    assert expected <= set(advice.optional_items)
    assert excluded.isdisjoint(advice.optional_items)


def test_equal_item_sets_keep_purchase_order_and_linked_items_break_ties(repo):
    # 安妮前两套三件相同，第二件分别为冰杖、面具。第三套的影焰与 3081 联动。
    default = build_advice(repo, LiveMatchState(LivePlayerState(1)), None)
    assert [r.label for r in default.routes] == ["冰杖第二件", "面具第二件", "影焰流"]
    assert default.selected_route_index == 0
    match = LiveMatchState(LivePlayerState(1, item_ids=(3118,), augment_ids=(3081,)))
    linked = build_advice(repo, match, None)
    assert linked.selected_route_index == 2 and 4645 not in linked.optional_items
    first, second = [build_advice(repo, match, None, route_index=i) for i in (0, 1)]
    assert (first.next_item, second.next_item) == (3116, 6653)
    assert 4645 in first.optional_items and 4645 in second.optional_items
    bought = LiveMatchState(replace(match.player, item_ids=(3118, 3116)))
    assert build_advice(repo, bought, None).selected_route_index == 0


def test_unordered_routes_do_not_claim_a_purchase_order(repo, monkeypatch):
    a, b, c = repo.get_core_builds(1)
    # 前两套只差购买顺序，第三套仍然可以用独有装备区分。
    monkeypatch.setitem(repo.bundle.core_builds, 1, [replace(a, ordered=False), b, replace(c, ordered=False)])
    routes = build_advice(repo, LiveMatchState(LivePlayerState(1)), None).routes
    assert [r.ordered for r in routes] == [False, True, False]
    assert not routes[0].label.endswith(("首件", "第二件", "第三件"))
    assert routes[1].label == "面具第二件" and routes[2].label == "影焰流"


def test_zero_games_hide_both_rates_but_zero_wins_still_show_zero(repo, monkeypatch):
    a, b, _ = repo.get_core_builds(1)
    empty = replace(a, games=0, wins=0, win_rate=0., pick_rate=0.)
    played = replace(b, games=1, wins=0, win_rate=0.)
    monkeypatch.setitem(repo.bundle.core_builds, 1, [empty, played])
    first, second = build_advice(repo, LiveMatchState(LivePlayerState(1)), None).routes
    assert first.games == 0 and first.win_rate is None and first.pick_rate is None
    assert second.win_rate == 0. and second.pick_rate == played.pick_rate


def test_shared_penetration_group_does_not_hide_routes_or_recommend_conflicting_buys(repo):
    match = LiveMatchState(LivePlayerState(901, item_ids=(3033, 3508)))
    advice = build_advice(repo, match, None)
    assert len(advice.routes) == 3 and advice.selected_route_index == 2
    selected = build_advice(repo, match, None, route_index=1)
    assert selected.routes == advice.routes and selected.core_items == (3508, 3036, 3031)
    assert selected.blocked_items == (3036,)
    assert selected.next_item == 3031 and 3036 not in selected.optional_items
    assert "互斥" in selected.reasons[1]


def test_route_validation_cap_and_fallback_without_fabricated_stats(repo, monkeypatch):
    match = LiveMatchState(LivePlayerState(1))
    a, b, c = repo.get_core_builds(1)
    invalid = [replace(a, items=ids) for ids in [(3118,), (3118, 3118, 3116), (3118, 3116, 999999)]]
    extra = replace(a, items=(3118, 3089, 4645))
    monkeypatch.setitem(repo.bundle.core_builds, 1, [*invalid, a, b, b, c, extra])
    assert [r.items for r in build_advice(repo, match, None).routes] == [a.items, b.items, c.items]
    monkeypatch.setitem(repo.bundle.core_builds, 1, invalid)
    fallback = build_advice(repo, match, None, route_index=2)
    assert fallback.selected_route_index == 0 and fallback.core_items == (3118, 4645, 3089)
    assert fallback.routes == (BuildRoute(0, "常用装备", fallback.core_items, is_recommended=True),)
    empty = build_advice(repo, LiveMatchState(LivePlayerState(999999)), None)
    assert not empty.routes and not empty.core_items and empty.next_item is None

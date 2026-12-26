"""静态数据源的字段含义与说明文本清洗。"""

from hextech_aram.data.metadata import (
    clean_description,
    parse_augments,
    parse_champions,
    parse_summoners,
)


def test_ddragon_numeric_key_and_icon_filenames():
    heroes = parse_champions(
        {"data": {"Aatrox": {"key": "266", "id": "Aatrox", "name": "暗裔剑魔", "tags": ["Fighter"]}}},
        "16.24.1",
    )
    assert heroes[266].en_key == "Aatrox"
    assert heroes[266].tags == ("Fighter",)
    assert heroes[266].icon_url.endswith("/16.24.1/img/champion/Aatrox.png")
    spells = parse_summoners(
        {"data": {"Snowball": {"key": "32", "name": "标记", "image": {"full": "SummonerSnowball.png"}}}},
        "16.24.1",
    )
    assert spells[32].name == "标记"
    assert spells[32].icon_url.endswith("/16.24.1/img/spell/SummonerSnowball.png")


def test_description_cleaning_uses_first_value_and_preserves_units():
    text = (
        "你的@spell1KeyBind@获得<scaleAP>%i:scaleAP%@HASTE@技能急速</scaleAP>。<br><br/>"
        "获得@Crit*100@%暴击，持续@spell.Augment_X:Time@秒。&nbsp;{{ Item_Keyword_OnHit }}"
        "<br>这个回合已造成的伤害：@f1@"
    )
    values = {"haste": [50.0, 60], "Crit": [0.4000000059604645, 0.5], "Time": [2.5]}
    assert clean_description(text, values) == "你的Q获得50技能急速。 获得40%暴击，持续2.5秒。 攻击特效"
    assert clean_description("@Zero@层", {"zero": [0, 1]}) == "0层"
    assert clean_description("获得@Missing@%暴击率。", {"Missing": []}) == "获得暴击率。"
    assert clean_description(None) == ""


def test_cherry_matches_id_and_arena_matches_name():
    cherry = [
        {"id": 2, "nameTRA": "同名", "augmentSmallIconPath": "/lol-game-data/assets/ASSETS/UX/A.png"},
        {
            "id": 4, "nameTRA": "同名", "augmentLargeIconPath": "/lol-game-data/assets/ASSETS/UX/B.png",
            "augmentDisplayTags": ["kAlly"], "summaryDescription": "获得<shield>护盾</shield>。",
        },
    ]
    arena = {
        "augments": [
            {"id": 4, "name": "同名", "desc": "说明甲"},
            {"id": 2, "name": "更名", "tooltip": "护盾值@hp@。", "dataValues": {"HP": [100]}},
            {"id": 6, "name": "独有", "desc": "说明丙"},
        ]
    }
    augments = parse_augments(cherry, arena, {4: "更名", 5: "独有"})
    assert augments[2].small_icon_url.endswith("/global/default/assets/ux/a.png")
    assert augments[2].description == "说明甲"
    assert augments[4].large_icon_url.endswith("/global/default/assets/ux/b.png")
    assert augments[4].tags == ("kAlly",)
    assert augments[4].summary == "获得护盾。"
    assert augments[4].description == augments[4].tooltip == "护盾值100。"
    assert augments[5].description == "说明丙"
    assert augments[5].small_icon_url == ""


def test_tooltip_can_reference_its_own_summary():
    effect = {
        "name": "会心治疗",
        "desc": "治疗可以暴击，造成额外的@CriticalHealCalc@。<br>获得%i:scaleCrit% @Crit*100@%暴击几率。",
        "tooltip": "{{ Cherry_CriticalHealing_Summary }}<br>当前适应之力：@f1@",
        "dataValues": {"Crit": [0.25]},
    }
    info = parse_augments([], {"augments": [effect]}, {1118: "会心治疗"})[1118]
    assert info.description == info.tooltip == "治疗可以暴击。 获得25%暴击几率。"


def test_missing_calculated_values_do_not_leave_broken_clauses():
    text = "击碎效果，至多在@MaxStacks@层时击碎@MaxShredTooltipOnly@%。"
    assert clean_description(text, {"MaxStacks": [20]}) == "击碎效果，至多叠加20层。"
    assert clean_description("造成@BaseDamage@外加@PercentDamage@最大生命值的伤害。") == "造成基于最大生命值的伤害。"
    assert clean_description("获得25%暴击几率。<br>获得@CritGranted@暴击几率。") == "获得25%暴击几率。"
    assert clean_description("施加{{ Item_Keyword_OnHit }}。") == "施加攻击特效。"
    assert clean_description("提供移动速度 {{ Item_Keyword_OnHit }}。") == "提供移动速度（攻击特效）。"

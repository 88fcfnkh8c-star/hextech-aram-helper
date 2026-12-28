"""城邦选项保留上游 ID 和稀有度，另用静态元数据区分。"""

from hextech_aram.data.metadata import AugmentInfo, parse_augments
from hextech_aram.data.repository import DataRepository
from hextech_aram.models import AugmentMeta


def test_offline_pentakill_choices_keep_full_statistics_and_skill_descriptions():
    tracked = DataRepository(offline=True).bundle.augments
    assert len(tracked) == 238
    assert {aid for aid, meta in tracked.items() if meta.is_event_choice} == {3170, 3171, 3172, 3173}
    for aid, skill in enumerate("QWER", 3170):
        meta = tracked[aid]
        assert meta.api_name == f"GoH_PentakillAug_{skill}"
        assert meta.rarity == "gold"
        assert skill in meta.description and "五杀乐队" in meta.description
        assert "20 技能急速" in meta.description and "10%" in meta.description
        assert all(term in meta.description for term in ("伤害", "治疗", "护盾", "非普通海克斯池"))


def test_event_detection_uses_api_prefix_or_rarity_and_preserves_existing_description():
    cherry = [
        {"id": 1, "augmentNameId": "gOHOther", "rarity": "kGold"},
        {"id": 2, "augmentNameId": None, "rarity": "kEventChoice"},
        {"id": 3, "augmentNameId": 42},
        {"id": 4, "augmentNameId": "GoH_PentakillAug_Q", "nameTRA": "重型"},
    ]
    arena = {"augments": [{"name": "重型", "desc": "上游说明"}]}
    parsed = parse_augments(cherry, arena, {5: "缺少静态记录"})
    assert {aid for aid, info in parsed.items() if info.is_event_choice} == {1, 2, 4}
    assert parsed[1].api_name == "gOHOther" and parsed[1].description == ""
    assert parsed[2].api_name == parsed[3].api_name == parsed[5].api_name == ""
    assert parsed[4].description == "上游说明"


def test_old_augment_constructors_default_to_normal_choices():
    info = AugmentInfo("旧数据", "", "", (), "", "", "")
    meta = AugmentMeta(1, "旧数据", "gold", "", "", (), "", "", "")
    for row in (info, meta):
        assert row.api_name == "" and row.is_event_choice is False

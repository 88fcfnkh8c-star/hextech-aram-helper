"""局内出装。威胁按敌方人数计算，每类威胁在单个英雄上最多记一次。"""

from collections.abc import Iterator

from ..config import Band
from ..data.repository import DataRepository
from ..models import BuildAdvice, EnemyThreats, ItemMeta, LiveMatchState, LivePlayerState

# 对定位标签没有表达的回复能力做补充。装备吸血、治疗辅助装另行统计。
_HEALERS = {
    "Aatrox", "Briar", "DrMundo", "Fiora", "Illaoi", "Kayn", "Maokai", "Milio",
    "Nami", "Nidalee", "Olaf", "Rhaast", "Senna", "Seraphine", "Sona", "Soraka",
    "Swain", "Sylas", "Trundle", "Vladimir", "Warwick", "Yuumi", "Zac",
}
# 炽天使之拥、魔切、末日寒冬同样表示对应的核心装备已经完成。
_EVOLVED = {3040: 3003, 3042: 3004, 3121: 3119}
_PENETRATION_GROUPS = ({3033, 3036, 6694, 3302}, {3135, 3137, 8010})


def hero_tags(repo: DataRepository, hero_id: int, band: Band | None) -> tuple[str, ...]:
    hero = repo.get_hero(hero_id, band) or repo.get_champion(hero_id)
    return hero.tags if hero else ()


def first_core_items(repo: DataRepository, hero_id: int) -> tuple[int, ...]:
    """选人和胜率榜共用 AramHex 的推荐顺序，不按单条路线的场次重排。"""
    return next((b.items for b in repo.get_core_builds(hero_id) if len(b.items) == 3), ())


def prefers_magic(tags: tuple[str, ...]) -> bool:
    # 复合定位优先区分以射手为主的英雄和以法师为主的英雄。
    return "Mage" in tags and tags[0] != "Marksman"


def _threats(repo: DataRepository, enemies: tuple[LivePlayerState, ...], band: Band | None) -> EnemyThreats:
    physical = magic = frontline = healing = 0
    for enemy in enemies:
        hero = repo.get_hero(enemy.hero_id, band) or repo.get_champion(enemy.hero_id)
        tags = hero.tags if hero else ()
        items = [i for iid in enemy.item_ids if (i := repo.get_item(iid)) and "Consumable" not in i.types]
        types = {t for i in items for t in i.types}
        names = " ".join(i.name for i in items)
        # 以出装补充定位，允许同一人兼有物理和法术威胁。
        ad = not prefers_magic(tags) and bool({"Marksman", "Fighter", "Assassin"}.intersection(tags))
        physical += (ad or bool(types & {"Damage", "CriticalStrike", "ArmorPenetration"})
                     or any(k in names for k in ("无尽之刃", "饮血剑", "破败王者")))
        magic += (prefers_magic(tags) or bool(types & {"SpellDamage", "AbilityPower", "MagicPenetration"})
                  or any(k in names for k in ("卢登", "法师之靴", "灭世者")))
        defensive = sum(
            bool({"Armor", "MagicResist", "SpellBlock"}.intersection(i.types))
            or any(k in i.name for k in ("狂徒", "心之钢", "血铠"))
            for i in items if "Boots" not in i.types
        )
        frontline += ("Tank" in tags or defensive >= 2
                      or (defensive >= 1 and ("Health" in types or "Fighter" in tags))
                      or any(k in names for k in ("心之钢", "狂徒铠甲")))
        healing += (bool(hero and hero.en_key in _HEALERS)
                    or bool(types & {"LifeSteal", "SpellVamp", "Omnivamp", "HealShieldPower"})
                    or any(k in names for k in ("饮血", "吸血", "贪欲", "救赎", "月石", "海力亚", "振奋", "焚天")))
    return EnemyThreats(physical, magic, frontline, healing)


def _fits(item: ItemMeta, tags: tuple[str, ...]) -> bool:
    types = set(item.types)
    if prefers_magic(tags):
        return not types & {"CriticalStrike", "ArmorPenetration", "Damage"}
    if "Marksman" in tags:
        return "SpellDamage" not in types or "Damage" in types
    return True


def _counters(threats: EnemyThreats, tags: tuple[str, ...]) -> Iterator[tuple[str, tuple[int, ...]]]:
    """同一行依次列出法师、坦克、物理输出的备选，护甲穿透与重伤可一件覆盖。"""
    if not tags:
        return
    if prefers_magic(tags):
        role = 0
    elif tags[0] == "Tank" or tags == ("Support",) or {"Support", "Tank"}.issubset(tags):
        role = 1
    else:
        role = 2
    if threats.magic >= 2:
        yield "补魔抗抵御法术伤害", ((3102, 2504), (2504, 4401, 3065), (3156, 3091, 3139))[role]
    if threats.physical >= 2:
        yield "补护甲抵御物理伤害", ((3157,), (3143, 3075, 3110), (6333, 3143))[role]
    if threats.healing:
        yield "用重伤限制治疗和吸血", ((3165,), (3075,), (3033, 6609))[role]
    if threats.frontline >= 2:
        if role == 0:
            yield "补法术穿透应对前排", (3135, 3137, 8010)
            yield "持续灼烧高生命值前排", (6653,)
        elif role == 1:
            yield "削减敌方魔抗帮助队友打前排", (8020,)
        else:
            yield "补护甲穿透应对前排", (3036, 6694, 3071, 3033, 3302)
            yield "按生命值造成伤害应对前排", (3153,)


def build_advice(repo: DataRepository, match: LiveMatchState, band: Band | None) -> BuildAdvice:
    player = match.player
    hid = player.hero_id
    tags = hero_tags(repo, hid, band)
    threats = _threats(repo, match.enemies, band)
    summary = (
        f"敌方 {len(match.enemies)} 人，物理威胁 {threats.physical} 人，法术威胁 {threats.magic} 人，"
        f"前排 {threats.frontline} 人，治疗或吸血 {threats.healing} 人"
    )
    owned = set(player.item_ids)
    owned.update(_EVOLVED[i] for i in player.item_ids if i in _EVOLVED)
    linked = dict.fromkeys(ref.item_id for aid in player.augment_ids for ref in repo.get_augment_items(hid, aid))
    common = [s.item_id for s in repo.get_hero_items(hid)]

    planned = owned.copy()

    def compatible(iid: int) -> bool:
        return not any(iid in group and (group - {iid}) & planned for group in _PENETRATION_GROUPS)

    def usable(iid: int) -> bool:
        item = repo.get_item(iid)
        return item is not None and _fits(item, tags) and compatible(iid)

    def name(iid: int) -> str:
        item = repo.get_item(iid)
        return item.name if item else str(iid)

    # 已购进度优先。定位只用于同进度路线的评分，不能排除法术射手等真实出装。
    routes = (b.items for b in repo.get_core_builds(hid) if len(b.items) == 3
              and all(i in owned or compatible(i) for i in b.items))
    core = max(routes, key=lambda ids: (
        len(owned.intersection(ids)), sum(map(usable, ids)), len(linked.keys() & ids),
    ), default=())
    if not core:
        for iid in dict.fromkeys([*linked, *common]):
            if usable(iid):
                core += (iid,)
                planned.add(iid)
                if len(core) == 3:
                    break
    completed = tuple(i for i in core if i in owned)
    next_item = next((i for i in core if i not in owned), None)
    if core:
        progress = f"核心装备已完成 {len(completed)}/{len(core)}"
        progress += f"，下一件建议{name(next_item)}" if next_item else "，可按敌方威胁选装"
    else:
        progress = "暂无该英雄的核心出装统计"
    reasons = [summary, progress]
    planned.update(core)
    optional = []
    for iid in linked:
        if iid not in owned and usable(iid):
            reasons.append(f"{name(iid)}与已选海克斯有联动")
            if iid not in planned:
                planned.add(iid)
                optional.append(iid)

    for reason, options in _counters(threats, tags):
        # 已完成或已经计划购买的同类对策不重复购买。
        choice = next((i for i in options if i in planned), None)
        if choice is None:
            choice = next((i for i in options if usable(i)), None)
            if choice is None:
                continue
            optional.append(choice)
            planned.add(choice)
        reasons.append(f"{name(choice)}可{reason}")

    for iid in common:
        if len(optional) >= 3:
            break
        if iid not in planned and usable(iid):
            optional.append(iid)
            planned.add(iid)
    spells = repo.get_hero_spells(hid, band)
    return BuildAdvice(
        hero_id=hid, core_items=core, completed_items=completed, next_item=next_item,
        optional_items=tuple(optional), reasons=tuple(reasons), threats=threats, threat_summary=summary,
        spell_combo=spells[0] if spells else None,
    )

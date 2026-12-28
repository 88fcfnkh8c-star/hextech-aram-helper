"""局内出装。威胁按敌方人数计算，每类威胁在单个英雄上最多记一次。"""

from collections.abc import Iterator

from ..config import Band
from ..data.repository import DataRepository
from ..models import BuildAdvice, BuildRoute, CoreBuild, EnemyThreats, ItemMeta, LiveMatchState, LivePlayerState

# 对定位标签没有表达的回复能力做补充。装备吸血、治疗辅助装另行统计。
_HEALERS = {
    "Aatrox", "Briar", "DrMundo", "Fiora", "Illaoi", "Kayn", "Maokai", "Milio",
    "Nami", "Nidalee", "Olaf", "Rhaast", "Senna", "Seraphine", "Sona", "Soraka",
    "Swain", "Sylas", "Trundle", "Vladimir", "Warwick", "Yuumi", "Zac",
}
# 炽天使之拥、魔切、末日寒冬同样表示对应的核心装备已经完成。
_EVOLVED = {3040: 3003, 3042: 3004, 3121: 3119}
_PENETRATION_GROUPS = ({3033, 3036, 6694, 3302}, {3135, 3137, 8010})
_SHORT_NAMES = {
    2501: "血铠", 2502: "无终", 2510: "黄昏", 2512: "猎魔弩", 2517: "饥渴", 3003: "大天使",
    3031: "无尽", 3032: "荒野箭", 3033: "重伤弓", 3036: "大轻语", 3065: "振奋", 3071: "黑切",
    3073: "刚壁", 3074: "贪欲", 3083: "狂徒", 3085: "飓风", 3087: "电刃", 3089: "帽子",
    3100: "巫妖", 3115: "纳什", 3116: "冰杖", 3119: "凛冬", 3124: "羊刀", 3146: "科技枪", 3153: "破败",
    3504: "香炉", 3748: "巨九", 4005: "帝国", 4633: "裂隙", 4646: "风暴", 6333: "死舞",
    6617: "月石", 6620: "海力亚", 6621: "黎明", 6653: "面具", 6655: "卢登", 6665: "贾修",
    6675: "纳沃利", 6694: "赛瑞尔达", 6696: "公理", 6698: "亵渎", 6699: "涡流剑", 8010: "放血者",
}


def hero_tags(repo: DataRepository, hero_id: int, band: Band | None) -> tuple[str, ...]:
    hero = repo.get_hero(hero_id, band) or repo.get_champion(hero_id)
    return hero.tags if hero else ()


def first_core_items(repo: DataRepository, hero_id: int) -> tuple[int, ...]:
    """选人沿用 AramHex 的推荐顺序，不按单条路线的场次重排。"""
    return next((b.items for b in repo.get_core_builds(hero_id) if len(b.items) == 3), ())


def _playstyle(items: tuple[ItemMeta, ...]) -> tuple[str, tuple[str, ...]]:
    """根据三件套识别玩法及选装倾向，允许射手走法强、法师走坦克等跨定位出装。"""
    types = {tag for item in items for tag in item.types}
    names = " ".join(item.name for item in items)
    if "HealShieldPower" in types or any(n in names for n in ("月石", "香炉", "海力亚", "黎明核心")):
        return "护盾辅助", ("Support",)
    defenses = {"Armor", "SpellBlock", "MagicResist"}
    if "心之钢" in names or sum(not defenses.isdisjoint(i.types) for i in items) >= 2:
        return "坦度续航", ("Tank",)
    ap_items = sum("SpellDamage" in i.types or "AbilityPower" in i.types for i in items)
    on_hit = "OnHit" in types and sum("AttackSpeed" in i.types for i in items) >= 2
    # 特效装可能同时提供法强和攻击力，只有法强占优时才选法师对策。
    if on_hit and ap_items > sum("Damage" in i.types for i in items):
        return "攻速特效", ("Mage",)
    if "CriticalStrike" in types:
        if "ArmorPenetration" in types:
            return "穿甲暴击", ("Marksman",)
        return ("暴击攻速" if "AttackSpeed" in types else "暴击爆发"), ("Marksman",)
    if on_hit:
        return "攻速特效", ("Marksman",)
    if ap_items >= 2:
        if "兰德里" in names or "黯炎火炬" in names:
            return "法强灼烧", ("Mage",)
        if "帝国指令" in names and "公理圆弧" not in names:
            return "法强消耗", ("Mage",)
        if "公理圆弧" in names or "残疫" in names:
            return "大招急速", ("Mage",)
        return ("法强续航" if "时光之杖" in names else "法强爆发"), ("Mage",)
    if "ArmorPenetration" in types:
        return "穿甲爆发", ()
    if "LifeSteal" in types or "SpellVamp" in types:
        return "吸血续航", ()
    return "持续输出", ()


def _distinct_label(build: CoreBuild, peers: list[tuple[int, ...]], items: dict[int, ItemMeta]) -> str:
    """同玩法优先突出独有装备，仅在数据源提供购买顺序时标明第几件出。"""
    ids = build.items
    for iid in ids:
        if all(iid not in other for other in peers):
            return _SHORT_NAMES.get(iid, items[iid].name[:4]) + "流"
    if not build.ordered:
        return ""
    same_set = [other for other in peers if set(other) == set(ids)]
    for pos, iid in enumerate(ids):
        if all(iid != other[pos] for other in same_set or peers):
            name = _SHORT_NAMES.get(iid, items[iid].name)
            return (name if len(name) <= 3 else name[-2:]) + ("首件", "第二件", "第三件")[pos]
    return ""


def _route_labels(builds: list[CoreBuild], styles: list[str], items: dict[int, ItemMeta]) -> list[str]:
    labels = []
    for index, build in enumerate(builds):
        label = styles[index]
        peers = [b.items for j, b in enumerate(builds) if j != index and styles[j] == label]
        if peers:
            label = _distinct_label(build, peers, items) or label
        labels.append(label if label not in labels else f"方案{index + 1}")
    return labels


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


def build_advice(
    repo: DataRepository, match: LiveMatchState, band: Band | None, *, route_index: int | None = None,
) -> BuildAdvice:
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

    # 页签始终保持数据源顺序。购入装备仅影响推荐，不移动玩家已选的路线。
    builds = []
    items = {}
    for build in repo.get_core_builds(hid):
        if len(build.items) != 3 or len(set(build.items)) != 3 or any(b.items == build.items for b in builds):
            continue
        items.update((iid, item) for iid in build.items if (item := repo.get_item(iid)))
        if all(iid in items for iid in build.items):
            builds.append(build)
            if len(builds) == 3:
                break

    def fit(index: int) -> tuple[bool, int, int, int]:
        ids = builds[index].items
        return (all(i in owned or compatible(i) for i in ids),
                len(owned.intersection(ids)), sum(map(usable, ids)), len(linked.keys() & ids))

    if builds:
        recommended = max(range(len(builds)), key=fit)
        selected = route_index if type(route_index) is int and 0 <= route_index < len(builds) else recommended
        profiles = [_playstyle(tuple(items[i] for i in b.items)) for b in builds]
        labels = _route_labels(builds, [label for label, _ in profiles], items)
        routes = tuple(
            BuildRoute(
                i, labels[i], b.items, win_rate=b.win_rate if b.games else None,
                pick_rate=b.pick_rate if b.games else None, games=b.games,
                is_recommended=i == recommended, ordered=b.ordered,
            )
            for i, b in enumerate(builds)
        )
        core = routes[selected].items
        tags = profiles[selected][1] or tags
    else:
        selected = 0
        core = ()
        for iid in dict.fromkeys([*linked, *common]):
            if usable(iid):
                core += (iid,)
                planned.add(iid)
                if len(core) == 3:
                    break
        routes = (BuildRoute(0, "常用装备", core, is_recommended=True),) if core else ()
    completed = tuple(i for i in core if i in owned)
    blocked = tuple(i for i in core if i not in owned and not compatible(i))
    next_item = next((i for i in core if i not in owned and i not in blocked), None)
    if core:
        progress = f"核心装备已完成 {len(completed)}/{len(core)}"
        if blocked:
            progress += f"，{'、'.join(map(name, blocked))}与已购装备互斥"
        progress += f"，下一件建议{name(next_item)}" if next_item else "，可按敌方威胁选装"
    else:
        progress = "暂无该英雄的核心出装统计"
    reasons = [summary, progress]
    planned.update(i for i in core if i not in blocked)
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
        spell_combo=spells[0] if spells else None, routes=routes, selected_route_index=selected, blocked_items=blocked,
    )

"""按 AramHex 原始表结构解析，将两套静态数据补入统一模型。"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..config import BANDS, Band
from ..models import (
    AugmentItemRef, AugmentMeta, BandStats, CoreBuild, DataMeta, DatasetBundle,
    HeroAugmentStat, HeroItemStat, HeroStat, ItemMeta, MatchCounts, SpellComboStat,
)
from ..ocr.augment_matcher import AugmentMatcher, normalize_text
from .metadata import ChampionInfo, SummonerInfo, parse_augments, parse_champions, parse_summoners
from .snapshot import SnapshotError


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise SnapshotError(f"{field} 必须是非空字符串")
    value.encode("utf-8")  # 拒绝 JSON 转义中孤立的代理码位。
    return value


def _id(value) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 < value <= 2**31 - 1:
        raise SnapshotError("数据 ID 必须是正整数")
    return value


def _array(value, field: str) -> list:
    if not isinstance(value, list):
        raise SnapshotError(f"{field} 必须是数组")
    return value


def _strings(value, field: str) -> tuple[str, ...]:
    return tuple(_text(s, field) for s in _array(value, field))


def _count(value, field: str) -> int:
    if type(value) is not int or value < 0:
        raise SnapshotError(f"{field} 必须是非负整数")
    return value


def _core_build(hero_id: int, row: dict) -> CoreBuild:
    items = tuple(map(_id, _array(row["items"], "核心装备")))
    if len(items) != 3 or len(set(items)) != 3 or type(row["ordered"]) is not bool:
        raise SnapshotError("核心三件套或顺序标记无效")
    if any(type(r) not in (int, float) or not 0 <= r <= 1 for r in (row["pick"], row["win"])):
        raise SnapshotError("核心三件套选取率或胜率无效")
    return CoreBuild(hero_id=hero_id, items=items, ordered=row["ordered"], games=row["games"],
                     wins=row["wins"], pick_rate=row["pick"], win_rate=row["win"])


def _load_band(docs: dict[str, Any], band: Band, champions: dict[int, ChampionInfo],
               spells: dict[int, SummonerInfo]) -> BandStats:
    prefix = "" if band == "all" else f"bands/{band}/"
    heroes = {}
    for key, row in docs[prefix + "heroes.json"].items():
        hero_id = _id(key)
        info = champions[hero_id]
        _text(row["name"], "英雄名称")
        _text(row["title"], "英雄称号")
        heroes[hero_id] = HeroStat(
            hero_id=hero_id, **row, en_key=info.en_key, tags=info.tags, icon_url=info.icon_url,
        )
    if not heroes:
        raise SnapshotError(f"{band} 分段英雄列表为空")

    augments = {
        _id(hid): [HeroAugmentStat(hero_id=int(hid), augment_id=_id(aid), **row)
                   for aid, row in choices.items()]
        for hid, choices in docs[prefix + "hero_augments.json"].items()
    }
    combos = {}
    for hid, rows in docs[prefix + "hero_spells.json"].items():
        # 4+32 和 32+4 是两条独立统计，按原始槽位顺序保留。
        combos[_id(hid)] = []
        for key, row in rows.items():
            first, second = map(_id, key.split("+"))
            a = spells.get(first, SummonerInfo(str(first), ""))
            b = spells.get(second, SummonerInfo(str(second), ""))
            combos[int(hid)].append(SpellComboStat(
                hero_id=int(hid), combo_key=key, spell_ids=(first, second),
                spell_names=(a.name, b.name), icon_urls=(a.icon_url, b.icon_url), **row,
            ))
    return BandStats(heroes, augments, combos)


def _load_refs(rows: dict) -> dict[tuple[int, int], list[AugmentItemRef]]:
    result = {}
    for hero_id, groups in rows.items():
        for aug_id, group in groups.items():
            base = MatchCounts(**group["baseline"])
            items = result[_id(hero_id), _id(aug_id)] = []
            for row in _array(group["items"], "关联装备"):
                if type(row["low_sample"]) is not bool:
                    raise SnapshotError("关联装备小样本标记无效")
                items.append(AugmentItemRef(
                    hero_id=int(hero_id), augment_id=int(aug_id), item_id=_id(row["item"]),
                    games=row["games"], wins=row["wins"], low_sample=row["low_sample"],
                    name=_text(row["name"], "关联装备名称"), style=_text(row["style"], "出装风格"),
                    style_holders=_count(row["style_holders"], "风格样本数"),
                    baseline=base, control=MatchCounts(**row["control"]),
                ))
    return result


def load_bundle(docs: dict[str, Any], *, is_fallback: bool = False) -> DatasetBundle:
    """同步、导入和读取共用同一解析路径，防止发布无法读取的新版数据。"""
    try:
        return _parse_bundle(docs, is_fallback)
    except SnapshotError:
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise SnapshotError(f"数据字段无效。{exc}") from exc


def _parse_bundle(docs: dict[str, Any], is_fallback: bool) -> DatasetBundle:
    meta = docs["meta.json"]
    matches = meta["matches"]
    if isinstance(matches, dict):
        matches = matches["valid"]
    version = docs["static/version.json"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SnapshotError("Data Dragon 版本格式错误")
    if not re.fullmatch(r"[0-9]+\.[0-9]+", meta["patch"]) or meta["mode"] != "normal":
        raise SnapshotError("统计版本或模式无效")
    for row in docs["static/champion.json"]["data"].values():
        _id(row["key"])
        _text(row["name"], "静态英雄名称")
        _text(row["title"], "静态英雄称号")
        _text(row["id"], "英雄英文名")
        _text(row["image"]["full"], "英雄头像")
        _strings(row["tags"], "英雄标签")
    for row in docs["static/summoner.json"]["data"].values():
        _id(row["key"])
        _text(row["name"], "技能名称")
        _text(row["image"]["full"], "技能图标")
    champions = parse_champions(docs["static/champion.json"], version)
    spells = parse_summoners(docs["static/summoner.json"], version)
    cherry = docs["static/cherry-augments.json"]
    arena = docs["static/arena.json"]
    if not (version and champions and spells and cherry and arena.get("augments")):
        raise SnapshotError("静态元数据不完整")

    names = {_id(key): _text(row["name"], "海克斯名称")
             for key, row in docs["augments.json"].items()}
    if not names or not all(map(normalize_text, names.values())):
        raise SnapshotError("海克斯列表为空或名称无法识别")
    # 效果、榜单和推荐仅使用有 AramHex 统计的 ID。补充 OCR 词库另读原始静态表。
    cherry = [row for row in cherry if _id(row["id"]) in names]
    for row in cherry:
        _text(row["nameTRA"], "海克斯静态名称")
        for field in ("augmentSmallIconPath", "augmentLargeIconPath"):
            if field in row:
                _text(row[field], "海克斯图标")
        _strings(row.get("augmentDisplayTags", []), "海克斯标签")
    for row in _array(arena["augments"], "效果列表"):
        _text(row["name"], "海克斯效果名称")
    effects = parse_augments(cherry, arena, names)
    augments = {}
    for key, row in docs["augments.json"].items():
        aug_id = int(key)
        effect = effects[aug_id]
        if row["rarity"] not in ("silver", "gold", "prismatic"):
            raise SnapshotError(f"海克斯 {aug_id} 的稀有度未知")
        augments[aug_id] = AugmentMeta(
            augment_id=aug_id, name=row["name"], rarity=row["rarity"],
            small_icon_url=effect.small_icon_url, large_icon_url=effect.large_icon_url,
            tags=effect.tags, summary=effect.summary, description=effect.description,
            tooltip=effect.tooltip, api_name=effect.api_name, is_event_choice=effect.is_event_choice,
        )

    bundle = DatasetBundle(
        meta=DataMeta(
            patch=meta["patch"], mode=meta["mode"], matches=_count(matches, "样本场次"),
            snapshot_at=_text(meta["snapshot_at"], "统计时间"),
            ddragon_version=version, is_fallback=is_fallback,
        ),
        champions=champions,
        bands={band: _load_band(docs, band, champions, spells) for band in BANDS},
        augments=augments,
        core_builds={
            _id(hid): [_core_build(int(hid), row) for row in _array(rows, "三件套列表")]
            for hid, rows in docs["core_builds.json"].items()
        },
        hero_augment_items=_load_refs(docs["hero_augment_items.json"]),
        hero_items={
            _id(hid): [HeroItemStat(hero_id=int(hid), item_id=_id(item_id), **row)
                       for item_id, row in rows.items()]
            for hid, rows in docs["hero_items.json"].items()
        },
        items={
            _id(key): ItemMeta(
                item_id=int(key), name=_text(row["name"], "装备名称"),
                icon=_text(row["icon"], "装备图标"), category=_text(row["category"], "装备分类"),
                into=tuple(map(_id, _array(row["into"], "合成表"))),
                source=_text(row["source"], "装备来源"), total=_count(row["total"], "装备价格"),
                types=_strings(row["types"], "装备标签"),
            )
            for key, row in docs["item_metadata.json"].items()
        },
    )
    # 不要求冷门英雄一定有出装记录，但已有的统计必须能查到对应元数据。
    heroes = bundle.bands["all"].heroes
    if _count(meta.get("heroes", len(heroes)), "英雄数量") != len(heroes):
        raise SnapshotError("英雄数量与 meta.json 不一致")
    if not bundle.items:
        raise SnapshotError("装备列表为空")
    if (bundle.core_builds.keys() - heroes.keys() or bundle.hero_items.keys() - heroes.keys()
            or any(h not in heroes or a not in augments for h, a in bundle.hero_augment_items)):
        raise SnapshotError("出装统计含未知英雄或强化 ID")
    for band, stats in bundle.bands.items():
        if stats.hero_spells.keys() - stats.heroes.keys():
            raise SnapshotError(f"{band} 分段存在未知英雄 ID")
        for hero_id, rows in stats.hero_augments.items():
            if hero_id not in stats.heroes or any(s.augment_id not in augments for s in rows):
                raise SnapshotError(f"{band} 分段的海克斯统计含未知英雄或强化 ID")
    referenced_items = {i for builds in bundle.core_builds.values() for b in builds for i in b.items}
    referenced_items.update(s.item_id for rows in bundle.hero_items.values() for s in rows)
    referenced_items.update(s.item_id for rows in bundle.hero_augment_items.values() for s in rows)
    if missing := referenced_items - bundle.items.keys():
        raise SnapshotError(f"缺少装备元数据 {sorted(missing)}")
    return bundle


@dataclass(frozen=True, slots=True)
class PreparedSnapshot:
    bundle: DatasetBundle
    matcher: AugmentMatcher


def supplemental_augment_name(row: dict) -> str | None:
    """在线词库和离线采样共用同一套静态名称筛选规则。"""
    name = row.get("nameTRA")
    if not isinstance(name, str):
        return None
    name = name.strip()
    # 只有这张有正式 ID 和内部名的问号卡允许纯标点，匿名占位仍需剔除。
    if (name in ("？？？", "???") and _id(row["id"]) == 1424
            and row.get("augmentNameId") == "ARAM_MissingPingAugment"):
        return name
    if not name.isprintable() or not any(ch.isalpha() for ch in name):
        return None
    placeholders = ("tft", "test", "placeholder", "测试", "占位")
    if any(normalize_text(value).startswith(placeholders)
           for value in (name, row.get("augmentNameId")) if isinstance(value, str)):
        return None
    return name


def _extra_augment_names(cherry: list[dict], tracked: dict[int, AugmentMeta]) -> Iterator[str]:
    """新强化可能早于统计表上线，只补充 OCR 词库。"""
    for row in cherry:
        if _id(row["id"]) in tracked:
            continue
        if name := supplemental_augment_name(row):
            yield name


def prepare_snapshot(docs: dict[str, Any], *, is_fallback: bool = False) -> PreparedSnapshot:
    """构建依赖统计数据的索引后才能提交磁盘或切换内存快照。"""
    bundle = load_bundle(docs, is_fallback=is_fallback)
    extras = _extra_augment_names(docs["static/cherry-augments.json"], bundle.augments)
    matcher = AugmentMatcher(list(bundle.augments.values()), extra_names=extras)
    return PreparedSnapshot(bundle, matcher)

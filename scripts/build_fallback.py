"""从已同步的常规 16.24 缓存重建离线样本，全程不访问网络。

统计来自 github.com/czgreat/aramhex-data（CC BY-NC 4.0，仅限非商用）。
样本只筛选记录，保留原始场次、胜率、排名和全量统计口径。
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hextech_aram.config import (
    ARAMHEX_LICENSE,
    ARAMHEX_LICENSE_URL,
    ARAMHEX_SOURCE,
    BANDS,
    CACHE_DIR,
    FALLBACK_DIR,
)
from hextech_aram.data.loader import supplemental_augment_name
from hextech_aram.data.metadata import parse_augments
from hextech_aram.ocr.augment_matcher import normalize_text

DEFAULT_SOURCE = CACHE_DIR / "aramhex" / "16.24" / "normal"


def most_played(rows: dict, limit: int) -> dict:
    keys = sorted(rows, key=lambda key: (-rows[key]["games"], key))
    return {key: rows[key] for key in keys[:limit]}


def fields(row: dict, *keys: str) -> dict:
    return {key: row[key] for key in keys if key in row}


def build_fallback(source: Path = DEFAULT_SOURCE, output: Path = FALLBACK_DIR) -> dict:
    """读取校验过的完整缓存，构建与在线数据目录同构的独立快照。"""
    if source.resolve() == output.resolve():
        raise ValueError("快照输出目录不能覆盖原始缓存")

    def read(name: str) -> Any:
        return json.loads((source / name).read_bytes())

    meta = read("meta.json")
    if meta["patch"] != "16.24" or meta["mode"] != "normal":
        raise ValueError("请提供 16.24 常规模式的完整缓存")
    # 源清单中的哈希只适用于未经抽样的原文件。
    meta.pop("files", None)

    heroes = read("heroes.json")
    # 补入常见代表英雄，方便使用固定英雄进行离线演示。
    selected = most_played(heroes, 36)
    selected.update(fields(heroes, "1", "22", "99", "103", "157", "222"))
    augments = read("augments.json")
    refs = read("hero_augment_items.json")
    cherry = read("static/cherry-augments.json")
    arena = read("static/arena.json")
    names = {int(key): row["name"] for key, row in augments.items()}
    enriched = parse_augments(cherry, arena, names)
    # 保留完整词典和真实场次，事件选项不占用普通池的效果与演练名额。
    normal_rarities = {key: row["rarity"] for key, row in augments.items()
                       if not enriched[int(key)].is_event_choice}
    overall = read("hero_augments.json")
    extra = {hid: list(refs.get(hid, {})) for hid in selected}
    for aid in normal_rarities:
        if enriched[int(aid)].description:
            best = max(selected, key=lambda hid: overall[hid].get(aid, {}).get("games", 0))
            extra[best].append(aid)

    builds = read("core_builds.json")
    hero_items = read("hero_items.json")
    items = read("item_metadata.json")
    for item in items.values():
        item["into"] = [key for key in item["into"] if key in items]
    common_items = {hid: most_played(hero_items[hid], 12) for hid in selected}
    # 部分双定位射手的热门路线全为法强装，额外保留普通攻击路线的真实统计。
    for champion in read("static/champion.json")["data"].values():
        hid = str(champion["key"])
        if hid in selected and "Marksman" in champion["tags"]:
            attack = {key: row for key, row in hero_items[hid].items()
                      if {"Damage", "AttackSpeed"}.intersection(items[key]["types"])
                      and "SpellDamage" not in items[key]["types"]}
            common_items[hid].update(most_played(attack, 3))
    files: dict[str, Any] = {
        "meta.json": meta,
        "core_builds.json": {hid: builds[hid][:3] for hid in selected},
        "hero_augment_items.json": {hid: refs.get(hid, {}) for hid in selected},
        "hero_items.json": common_items,
        "item_metadata.json": items,
    }
    # OCR 和实时客户端需要完整的名称词典，只有分段统计做抽样。
    for band in BANDS:
        prefix = "" if band == "all" else f"bands/{band}/"
        stats = read(prefix + "heroes.json")
        choices = overall if band == "all" else read(prefix + "hero_augments.json")
        spells = read(prefix + "hero_spells.json")
        sample = {}
        for hid in selected:
            rows = most_played(choices[hid], 12)
            rows.update(fields(choices[hid], *extra[hid]))
            # 确保每个英雄在各分段都能按稀有度演练三选一。
            for rarity in ("silver", "gold", "prismatic"):
                if sum(normal_rarities.get(key) == rarity for key in rows) < 3:
                    pool = {k: v for k, v in choices[hid].items() if normal_rarities.get(k) == rarity}
                    rows.update(most_played(pool, 3))
            sample[hid] = rows
        files[prefix + "heroes.json"] = fields(stats, *selected)
        files[prefix + "hero_augments.json"] = sample
        files[prefix + "hero_spells.json"] = {
            hid: most_played(spells[hid], 4) for hid in selected
        }

    files["augments.json"] = {key: augments[key] for key in sorted(augments)}
    files["static/version.json"] = read("static/version.json")
    for filename in ("champion", "summoner"):
        name = f"static/{filename}.json"
        data = read(name)
        data["data"] = {
            key: fields(row, "id", "key", "name", "title", "tags", "image")
            for key, row in data["data"].items()
        }
        files[name] = data

    cherry_sample = [
        fields(row, "id", "augmentNameId", "nameTRA", "summaryDescription", "rarity",
               "augmentSmallIconPath", "augmentLargeIconPath", "augmentDisplayTags")
        for row in cherry if str(row["id"]) in augments
    ]
    lookup = set(names.values()) | {row.get("nameTRA") for row in cherry_sample}
    arena_sample = {"augments": [
        fields(row, "name", "apiName", "desc", "tooltip", "dataValues")
        for row in arena["augments"] if row["name"] in lookup
    ]}
    files["static/arena.json"] = arena_sample
    descriptions = sum(bool(row.description) for row in parse_augments(
        cherry_sample, arena_sample, names
    ).values() if not row.is_event_choice)
    if len(selected) < 30 or descriptions < 60:
        raise ValueError("样本中英雄不足 30 个或带中文效果的海克斯不足 60 个")

    # 与在线 OCR 一样按静态表原序保留每个补充名的首条记录，不扩充统计或效果表。
    seen = {normalize_text(name) for name in names.values()}
    for row in cherry:
        if str(row["id"]) in augments or not (name := supplemental_augment_name(row)):
            continue
        key = normalize_text(name) or name
        if key not in seen:
            seen.add(key)
            cherry_sample.append(fields(row, "id", "augmentNameId", "nameTRA"))
    files["static/cherry-augments.json"] = cherry_sample

    meta["sample"] = {
        "source": ARAMHEX_SOURCE,
        "license": f"{ARAMHEX_LICENSE}（仅限非商用）",
        "license_url": ARAMHEX_LICENSE_URL,
        "static_sources": ["Riot Data Dragon", "CommunityDragon"],
        "source_heroes": meta["heroes"],
        "heroes": len(selected),
        "augments": len(augments),
        "descriptions": descriptions,
        "method": "按场次取前 36 名英雄并补充常用英雄，各分段保留常用海克斯及技能组合，"
                  "另保留有中文效果的代表组合与关联出装，各稀有度至少保留三项。"
                  "英雄与海克斯词典完整保留。补充射手普攻装备，仅保留可查的装备合成关系。"
                  "排名、胜率与总对局数沿用原始数据。",
    }
    meta["heroes"] = len(selected)
    for name, payload in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
    return meta["sample"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="完整缓存目录")
    parser.add_argument("--output", type=Path, default=FALLBACK_DIR, help="离线快照目录")
    args = parser.parse_args()
    print(json.dumps(build_fallback(args.source, args.output), ensure_ascii=False, indent=2))

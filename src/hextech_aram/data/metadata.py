"""解析 Data Dragon 与 CommunityDragon 的中文静态元数据，不访问网络。"""

import math
import re
from dataclasses import dataclass
from html import unescape
from typing import Any

from ..models import ChampionInfo

_DDRAGON_CDN = "https://ddragon.leagueoflegends.com/cdn"
_CDRAGON_ASSETS = "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default"


@dataclass(frozen=True, slots=True)
class SummonerInfo:
    name: str
    icon_url: str


@dataclass(frozen=True, slots=True)
class AugmentInfo:
    name: str
    small_icon_url: str
    large_icon_url: str
    tags: tuple[str, ...]
    summary: str
    description: str
    tooltip: str
    api_name: str = ""
    is_event_choice: bool = False


def parse_champions(payload: dict[str, Any], version: str) -> dict[int, ChampionInfo]:
    """Data Dragon 的 key 是数字编号，id 才是英文名。"""
    result = {}
    for key, row in payload.get("data", {}).items():
        en_key = row.get("id") or key
        image = row.get("image", {}).get("full") or f"{en_key}.png"
        result[int(row["key"])] = ChampionInfo(
            row["name"], en_key, tuple(row.get("tags") or ()),
            f"{_DDRAGON_CDN}/{version}/img/champion/{image}",
            row.get("title", ""),
        )
    return result


def parse_summoners(payload: dict[str, Any], version: str) -> dict[int, SummonerInfo]:
    result = {}
    for key, row in payload.get("data", {}).items():
        image = row.get("image", {}).get("full") or f"{row.get('id') or key}.png"
        result[int(row["key"])] = SummonerInfo(
            row["name"], f"{_DDRAGON_CDN}/{version}/img/spell/{image}",
        )
    return result


def _augment_icon(path: str | None) -> str:
    if not path:
        return ""
    asset = path.lower().lstrip("/").removeprefix("lol-game-data/assets/")
    return f"{_CDRAGON_ASSETS}/{asset}"


_SPELL_KEYS = {f"spell{index}keybind": key for index, key in enumerate("QWER", 1)}
_PENTAKILL_SKILLS = {f"GoH_PentakillAug_{key}".casefold(): key for key in "QWER"}
_KEYWORDS = {"Item_Keyword_OnHit": "攻击特效", "Item_Grievous_Wounds": "重伤"}


def clean_description(text: str | None, data_values: dict[str, Any] | None = None) -> str:
    """取第一个等级的数值。去掉只能在对局中计算的读数，避免把未知值当作零。"""
    if not text:
        return ""
    values = {k.casefold(): v for k, v in (data_values or {}).items()}

    def replace(match: re.Match[str]) -> str:
        # 同时支持 @Amount@、@CritChance*100@% 和 @spell.Augment_X:Duration@。
        key, _, factor = match[1].casefold().rpartition(":")[-1].partition("*")
        if key in _SPELL_KEYS:
            return _SPELL_KEYS[key]
        value = values.get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        try:
            number = float(value) * float(factor or 1)
        except (ValueError, TypeError, OverflowError):
            return ""
        if not math.isfinite(number):
            return ""
        # 游戏数据中有 0.4000000059604645 一类浮点尾差。
        return f"{number:.5f}".rstrip("0").rstrip(".") + match[2]

    text = re.sub(r"<br\s*/?>|</p>", "\n", unescape(text), flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>|%i:[^%]+%[ \t]*", "", text)
    # 「施加攻击特效」中的关键词是宾语，跟在伤害或属性后面则是注释。
    text = re.sub(
        r"(?<=伤害|强度|速度|灼烧|敌人|@%)[ \t]*\{\{\s*Item_Keyword_OnHit\s*\}\}",
        "（攻击特效）", text,
    )
    text = re.sub(r"\{\{(.*?)\}\}", lambda m: _KEYWORDS.get(m[1].strip(), ""), text)
    # tooltip 常带「这个回合已造成的伤害：@f1@」等计数器。
    text = re.sub(r"(?im)^[^\n：:]*[：:]\s*@f\d+(?:\*100)?@%?\s*$", "", text)
    text = re.sub(r"@([^@\n]+)@(%?)", replace, text)
    text = re.sub(r"\(\s*\)|（\s*）", "", text)
    # 动态计算项缺失时保留可确定的层数和效果，清理被截断的从句。
    text = re.sub(r"至多在(\d+)层时(?:击碎|提供)(?=。)", r"至多叠加\1层", text)
    text = text.replace("，造成额外的。", "。").replace("造成外加最大生命值的", "造成基于最大生命值的")
    text = text.replace("额外+ ", "额外伤害，包括").replace("秒的的", "秒的")
    text = re.sub(r"(获得\d+%暴击几率。)\s*获得暴击几率。", r"\1", text)
    return " ".join(text.split())


def parse_augments(
    cherry: list[dict[str, Any]], arena: dict[str, Any], names: dict[int, str] | None = None,
) -> dict[int, AugmentInfo]:
    """图标和标签严格按数字 ID 对齐。Arena 属于另一套 ID，只用中文名匹配说明。"""
    by_id = {int(row["id"]): row for row in cherry}
    by_name = {row["name"]: row for row in arena.get("augments", []) if row.get("name")}
    names = names or {}
    result = {}
    for aug_id in by_id.keys() | names.keys():
        row = by_id.get(aug_id, {})
        api_name = row.get("augmentNameId")
        if not isinstance(api_name, str):
            api_name = ""
        api_key = api_name.casefold()
        # 五杀乐队等城邦选项在静态表中也可能被标为 kGold。
        is_event_choice = api_key.startswith("goh") or row.get("rarity") == "kEventChoice"
        cherry_name = row.get("nameTRA") or ""
        name = names.get(aug_id) or cherry_name
        effect = by_name.get(name) or by_name.get(cherry_name, {})
        values = effect.get("dataValues")
        summary = clean_description(row.get("summaryDescription"), values)
        description = clean_description(effect.get("desc"), values)
        # 部分 tooltip 只引用自身的摘要，后接当前对局的动态计数器。
        tooltip_text = re.sub(
            r"\{\{\s*Cherry_\w+_Summary\s*\}\}", lambda _: description, effect.get("tooltip") or "",
        )
        tooltip = clean_description(tooltip_text, values)
        description = description or tooltip or summary
        if not description and (skill := _PENTAKILL_SKILLS.get(api_key)):
            description = (
                f"强化你的 {skill} 技能，+20 技能急速、+10% 额外伤害与治疗/护盾效果。"
                "五杀乐队主题局专属强化，非普通海克斯池。"
            )
        result[aug_id] = AugmentInfo(
            name=name,
            small_icon_url=_augment_icon(row.get("augmentSmallIconPath")),
            large_icon_url=_augment_icon(row.get("augmentLargeIconPath")),
            tags=tuple(row.get("augmentDisplayTags") or ()),
            summary=summary,
            description=description,
            tooltip=tooltip,
            api_name=api_name,
            is_event_choice=is_event_choice,
        )
    return result

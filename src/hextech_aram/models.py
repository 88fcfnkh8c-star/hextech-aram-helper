"""数据层与后续选人、局内、个人记录模块共用的领域模型。ID 统一为整数，比例为 0~1。"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from .config import ARAMHEX_LICENSE, ARAMHEX_SOURCE, Band, OcrRegion

Rarity = Literal["silver", "gold", "prismatic"]


@dataclass(frozen=True, slots=True)
class ChampionInfo:
    name: str
    en_key: str
    tags: tuple[str, ...]
    icon_url: str
    title: str = ""


@dataclass(frozen=True, slots=True)
class MatchCounts:
    games: int
    wins: int

    def __post_init__(self) -> None:
        if (type(self.games) is not int or type(self.wins) is not int
                or not 0 <= self.wins <= self.games < 2**63):
            raise ValueError("胜场与场次不一致")

    @property
    def rate(self) -> float | None:
        return self.wins / self.games if self.games else None


@dataclass(frozen=True, slots=True)
class WinStat(MatchCounts):
    win_rate: float
    low_sample: bool

    def __post_init__(self) -> None:
        MatchCounts.__post_init__(self)
        if (type(self.win_rate) not in (float, int) or not 0 <= self.win_rate <= 1
                or type(self.low_sample) is not bool):
            raise ValueError("胜率或小样本标记无效")


@dataclass(frozen=True, slots=True)
class HeroStat(WinStat):
    hero_id: int
    name: str
    title: str
    rank: int
    pick_rate: float
    en_key: str
    tags: tuple[str, ...]
    icon_url: str

    def __post_init__(self) -> None:
        WinStat.__post_init__(self)
        if (type(self.rank) is not int or self.rank < 1
                or type(self.pick_rate) not in (float, int) or not 0 <= self.pick_rate <= 1):
            raise ValueError("英雄排名或选取率无效")
        if not isinstance(self.name, str) or not isinstance(self.title, str):
            raise ValueError("英雄名称或称号无效")


@dataclass(frozen=True, slots=True)
class AugmentMeta:
    augment_id: int
    name: str
    rarity: Rarity
    small_icon_url: str
    large_icon_url: str
    tags: tuple[str, ...]
    summary: str
    description: str
    tooltip: str
    api_name: str = ""
    is_event_choice: bool = False


@dataclass(frozen=True, slots=True)
class HeroAugmentStat(WinStat):
    hero_id: int
    augment_id: int


@dataclass(frozen=True, slots=True)
class CoreBuild(MatchCounts):
    hero_id: int
    items: tuple[int, ...]
    ordered: bool
    pick_rate: float
    win_rate: float


@dataclass(frozen=True, slots=True)
class AugmentItemRef(MatchCounts):
    hero_id: int
    augment_id: int
    item_id: int
    name: str
    low_sample: bool
    style: str
    style_holders: int
    baseline: MatchCounts
    control: MatchCounts


@dataclass(frozen=True, slots=True)
class HeroItemStat(WinStat):
    hero_id: int
    item_id: int


@dataclass(frozen=True, slots=True)
class ItemMeta:
    item_id: int
    name: str
    category: str
    icon: str
    into: tuple[int, ...]
    source: str
    total: int
    types: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SpellComboStat(WinStat):
    hero_id: int
    combo_key: str
    spell_ids: tuple[int, int]
    spell_names: tuple[str, str]
    icon_urls: tuple[str, str]


@dataclass(frozen=True, slots=True)
class DataMeta:
    patch: str
    mode: str
    matches: int
    snapshot_at: str
    ddragon_version: str
    is_fallback: bool
    source: str = ARAMHEX_SOURCE
    license: str = ARAMHEX_LICENSE


@dataclass(slots=True)
class BandStats:
    heroes: dict[int, HeroStat]
    hero_augments: dict[int, list[HeroAugmentStat]]
    hero_spells: dict[int, list[SpellComboStat]]


@dataclass(slots=True)
class DatasetBundle:
    meta: DataMeta
    bands: dict[Band, BandStats]
    augments: dict[int, AugmentMeta]
    core_builds: dict[int, list[CoreBuild]]
    hero_augment_items: dict[tuple[int, int], list[AugmentItemRef]]
    hero_items: dict[int, list[HeroItemStat]]
    items: dict[int, ItemMeta]
    champions: dict[int, ChampionInfo] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BenchChampionInfo:
    hero_id: int
    available: bool = True


@dataclass(frozen=True, slots=True)
class ChampSelectState:
    hero_id: int | None = None
    ally_hero_ids: tuple[int, ...] = ()
    bench: tuple[BenchChampionInfo, ...] = ()
    rerolls: int = 0
    remaining_seconds: float = 0


@dataclass(frozen=True, slots=True)
class LivePlayerState:
    hero_id: int
    level: int = 1
    item_ids: tuple[int, ...] = ()
    augment_ids: tuple[int, ...] = ()
    kills: int = 0
    deaths: int = 0
    assists: int = 0
    is_dead: bool = False
    respawn_timer: float = 0
    summoner_name: str = ""


@dataclass(frozen=True, slots=True)
class LiveMatchState:
    player: LivePlayerState
    elapsed_seconds: float = 0
    allies: tuple[LivePlayerState, ...] = ()
    enemies: tuple[LivePlayerState, ...] = ()
    offered_augments: tuple[int, ...] = ()
    game_mode: str = ""
    game_id: str = ""


@dataclass(frozen=True, slots=True)
class AugmentRecommendation:
    augment_id: int
    score: float
    reasons: tuple[str, ...] = ()
    stat: HeroAugmentStat | None = None
    raw_win_rate: float | None = None
    smoothed_win_rate: float = 0
    delta_win_rate: float = 0
    games: int = 0
    low_sample: bool = False
    tier: str = ""
    linked_items: tuple[AugmentItemRef, ...] = ()
    is_best: bool = False
    action_label: str = ""
    tier_cn: str = ""
    strategy: str = "balanced"
    # 仅供展示，当前分段没有此英雄的样本时也不参与推荐排序。
    reference_win_rate: float | None = None
    reference_delta: float | None = None
    reference_games: int = 0
    reference_tier: str = ""
    reference_tier_cn: str = ""
    reference_source: Literal["", "all_band", "global"] = ""


@dataclass(frozen=True, slots=True)
class GlobalAugmentStat:
    augment_id: int
    name: str
    rarity: Rarity
    total_games: int
    weighted_win_rate: float
    avg_delta_win_rate: float
    tier: str
    # 英雄 ID、平滑胜率、相对基准涨幅、场次。
    top_heroes: tuple[tuple[int, float, float, int], ...]


@dataclass(frozen=True, slots=True)
class DetectedHudCard:
    slot_index: int
    augment_id: int | None
    raw_text: str
    confidence: float
    rect_ratio: OcrRegion


@dataclass(frozen=True, slots=True)
class ChampSwapRecommendation:
    current_hero_id: int
    target_hero_id: int
    score_delta: float
    reasons: tuple[str, ...] = ()
    score: float = 0
    current_win_rate: float | None = None
    target_win_rate: float | None = None
    delta_win_rate: float | None = None
    current_tier: str = ""
    target_tier: str = ""
    action_label: str = ""


@dataclass(slots=True)
class ChampSelectAdvice:
    composition: dict[str, int]
    weaknesses: tuple[str, ...]
    bench: list[ChampSwapRecommendation]
    swaps: list[ChampSwapRecommendation]


@dataclass(frozen=True, slots=True)
class EnemyThreats:
    """按敌方英雄人数计数，同一名英雄可同时贡献多种威胁。"""

    physical: int = 0
    magic: int = 0
    frontline: int = 0
    healing: int = 0


@dataclass(frozen=True, slots=True)
class BuildRoute:
    index: int
    label: str
    items: tuple[int, ...]
    win_rate: float | None = None
    pick_rate: float | None = None
    games: int = 0
    is_recommended: bool = False
    ordered: bool = True


@dataclass(frozen=True, slots=True)
class BuildAdvice:
    hero_id: int
    core_items: tuple[int, ...]
    optional_items: tuple[int, ...] = ()
    reasons: tuple[str, ...] = ()
    completed_items: tuple[int, ...] = ()
    next_item: int | None = None
    threats: EnemyThreats = EnemyThreats()
    threat_summary: str = ""
    spell_combo: SpellComboStat | None = None
    routes: tuple[BuildRoute, ...] = ()
    selected_route_index: int = 0
    blocked_items: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class PersonalMatchRecord:
    match_id: str
    played_at: datetime
    patch: str
    player: LivePlayerState
    won: bool
    duration_seconds: int
    band: Band = "all"
    notes: str = ""

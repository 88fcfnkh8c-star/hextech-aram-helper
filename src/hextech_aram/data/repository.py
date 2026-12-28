"""只读查询入口。启动只访问磁盘，切换分段不重新解码，也不请求网络。"""

from operator import attrgetter
from pathlib import Path

from ..config import BANDS, CACHE_DIR, FALLBACK_DIR, FROZEN, PACKAGED_FALLBACK_DIR, Band
from ..models import (
    AugmentItemRef, AugmentMeta, BandStats, ChampionInfo, CoreBuild, DataMeta, DatasetBundle,
    HeroAugmentStat, HeroItemStat, HeroStat, ItemMeta, SpellComboStat,
)
from .icons import IconCache
from .loader import PreparedSnapshot, prepare_snapshot
from .snapshot import ALL_FILES, DATA_ERRORS, decode_files, read_cache

__all__ = ["DataRepository", "IconCache"]


def _load_fallback(root: Path) -> PreparedSnapshot:
    files = {name: (root / name).read_bytes() for name in ALL_FILES}
    return prepare_snapshot(decode_files(files), is_fallback=True)


class DataRepository:
    def __init__(self, cache_dir: Path = CACHE_DIR, fallback_dir: Path = FALLBACK_DIR,
                 band: Band = "all", *, offline: bool = False):
        self.cache_dir = Path(cache_dir)
        self.fallback_dir = Path(fallback_dir)
        self.offline = offline
        self.set_band(band)
        self.load()

    def load(self) -> DatasetBundle:
        """同步或导入成功后可再次调用。缓存缺失、损坏或版本不兼容时换用完整离线样本。"""
        self.cache_error: str | None = None
        self.fallback_error: str | None = None
        if not self.offline:
            try:
                manifest, files = read_cache(self.cache_dir)
                self.snapshot = prepare_snapshot(decode_files(files, manifest))
                return self.bundle
            except DATA_ERRORS as exc:
                self.cache_error = str(exc)
        try:
            self.snapshot = _load_fallback(self.fallback_dir)
        except DATA_ERRORS as exc:
            # 绿色版旁的旧样本可能只剩部分文件，整套切回包内数据，避免拼接不同版本。
            if (not FROZEN or self.fallback_dir != FALLBACK_DIR
                    or self.fallback_dir == PACKAGED_FALLBACK_DIR):
                raise
            self.snapshot = _load_fallback(PACKAGED_FALLBACK_DIR)
            self.fallback_error = f"外部离线样本 {self.fallback_dir} 加载失败，已使用内置离线样本。{exc}"
        return self.bundle

    @property
    def bundle(self) -> DatasetBundle:
        return self.snapshot.bundle

    @property
    def meta(self) -> DataMeta:
        return self.bundle.meta

    @property
    def using_fallback(self) -> bool:
        return self.meta.is_fallback

    def set_band(self, band: Band) -> None:
        if band not in BANDS:
            raise ValueError(f"未知分段 {band!r}，可选 {', '.join(BANDS)}")
        self.band = band

    def _stats(self, band: Band | None) -> BandStats:
        key = self.band if band is None else band
        if key not in BANDS:
            raise ValueError(f"未知分段 {key!r}")
        return self.bundle.bands[key]

    def get_hero(self, hero_id: int, band: Band | None = None) -> HeroStat | None:
        return self._stats(band).heroes.get(int(hero_id))

    def find_hero_by_name(self, name_or_en_key: str) -> HeroStat | None:
        term = name_or_en_key.strip().casefold()
        if term:
            for hero in self._stats(None).heroes.values():
                if term in (hero.name.casefold(), hero.title.casefold(), hero.en_key.casefold()):
                    return hero
        return None

    def list_heroes(self, band: Band | None = None) -> list[HeroStat]:
        return sorted(self._stats(band).heroes.values(), key=attrgetter("rank"))

    def list_champions(self) -> dict[int, ChampionInfo]:
        """包含离线样本中没有胜率的英雄，供实时名称映射。"""
        return self.bundle.champions.copy()

    def get_champion(self, hero_id: int) -> ChampionInfo | None:
        return self.bundle.champions.get(int(hero_id))

    def get_augment(self, aug_id: int) -> AugmentMeta | None:
        return self.bundle.augments.get(int(aug_id))

    def get_all_augments(self) -> list[AugmentMeta]:
        return list(self.bundle.augments.values())

    def get_hero_augments(self, hero_id: int, band: Band | None = None) -> list[HeroAugmentStat]:
        rows = self._stats(band).hero_augments.get(int(hero_id), [])
        return sorted(rows, key=attrgetter("games"), reverse=True)

    def get_normal_hero_augments(self, hero_id: int, band: Band | None = None) -> list[HeroAugmentStat]:
        """普通池用于优选榜、演练和预览。实战指定候选仍查完整统计。"""
        return [row for row in self.get_hero_augments(hero_id, band)
                if not self.bundle.augments[row.augment_id].is_event_choice]

    def get_core_builds(self, hero_id: int) -> list[CoreBuild]:
        return list(self.bundle.core_builds.get(int(hero_id), []))

    def get_augment_items(self, hero_id: int, aug_id: int) -> list[AugmentItemRef]:
        return list(self.bundle.hero_augment_items.get((int(hero_id), int(aug_id)), []))

    def get_hero_items(self, hero_id: int) -> list[HeroItemStat]:
        rows = self.bundle.hero_items.get(int(hero_id), [])
        return sorted(rows, key=attrgetter("games"), reverse=True)

    def get_item(self, item_id: int) -> ItemMeta | None:
        return self.bundle.items.get(int(item_id))

    def get_hero_spells(self, hero_id: int, band: Band | None = None) -> list[SpellComboStat]:
        rows = self._stats(band).hero_spells.get(int(hero_id), [])
        return sorted(rows, key=attrgetter("games"), reverse=True)

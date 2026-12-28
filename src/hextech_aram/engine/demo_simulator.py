"""仅用本地仓库生成演练状态，不接触游戏或自动写入战绩。"""

from datetime import datetime
from random import Random
from uuid import uuid4

from ..data.repository import DataRepository
from ..models import BenchChampionInfo, ChampSelectState, LiveMatchState, LivePlayerState, PersonalMatchRecord
from .build import build_advice, first_core_items, prefers_magic
from .recommender import smoothed_win_rate

_RARITIES = {"棱彩": "prismatic", "黄金": "gold", "白银": "silver"}
_SCENARIOS = {"重AP": "ap", "重坦": "tank", "高治疗": "healing", "混合": "mixed"}


class DemoSimulator:
    def __init__(self, repo: DataRepository, *, seed: int | None = None):
        self.repo = repo
        self.random = Random(seed)

    def champ_select(self, scenario: str = "mage") -> ChampSelectState:
        """默认用五法师展示缺前排问题，也可指定射手队或各位置均衡的队伍。"""
        heroes = self.repo.list_heroes()
        if scenario != "mage":
            lineups = {
                "marksman": [("Marksman", None)] * 5,
                # 双定位英雄的伤害倾向未必与第二标签一致。保证两位物理、两位法术。
                "balanced": [("Tank", None), ("Mage", True), ("Marksman", False),
                             ("Fighter", False), ("Support", True)],
            }
            if scenario not in lineups or len(heroes) < 10:
                raise ValueError("当前分段无法演练该阵容")
            self.random.shuffle(heroes)
            team = []
            for role, magic in lineups[scenario]:
                hero = next((h for h in heroes if role in h.tags and
                             (magic is None or prefers_magic(h.tags) == magic)), None)
                if not hero:
                    raise ValueError("当前分段缺少演练该阵容所需的英雄")
                heroes.remove(hero)
                team.append(hero.hero_id)
            return ChampSelectState(
                hero_id=team[0], ally_hero_ids=tuple(team[1:]),
                bench=tuple(BenchChampionInfo(h.hero_id) for h in heroes[:5]),
                rerolls=self.random.randint(1, 2), remaining_seconds=self.random.randint(15, 55),
            )
        mages = [h.hero_id for h in heroes if "Mage" in h.tags and not {"Tank", "Fighter", "Marksman"}.intersection(h.tags)]
        tanks = [h.hero_id for h in heroes if "Tank" in h.tags]
        marksmen = [h.hero_id for h in heroes if "Marksman" in h.tags and "Tank" not in h.tags]
        if len(mages) < 5 or len(tanks) < 2 or not marksmen or len(heroes) < 10:
            raise ValueError("当前分段的英雄不足以演练选人")
        current = self.random.choice(mages[len(mages) // 2:])
        allies = self.random.sample([hid for hid in mages if hid != current], 4)
        bench = self.random.sample(tanks, 2) + [self.random.choice(marksmen)]
        used = {current, *allies, *bench}
        bench += self.random.sample([h.hero_id for h in heroes if h.hero_id not in used], 2)
        self.random.shuffle(bench)
        return ChampSelectState(
            hero_id=current, ally_hero_ids=tuple(allies), bench=tuple(BenchChampionInfo(h) for h in bench),
            rerolls=self.random.randint(1, 2), remaining_seconds=self.random.randint(15, 55),
        )

    def augment_choices(self, hero_id: int, rarity: str | None = None, *,
                        excluded: tuple[int, ...] = ()) -> tuple[int, ...]:
        """随机时先抽稀有度，再从平滑胜率的高、中、低三段各抽一张。"""
        hero = self.repo.get_hero(hero_id)
        if not hero:
            raise ValueError("当前分段暂无该英雄的海克斯统计")
        available = [s for s in self.repo.get_normal_hero_augments(hero_id)
                     if s.games and s.augment_id not in excluded]
        if rarity in (None, "随机", "random"):
            options = [key for key in _RARITIES.values()
                       if sum(self.repo.get_augment(s.augment_id).rarity == key for s in available) >= 3]
            if not options:
                raise ValueError("剩余海克斯样本不足，请清空已选或切换英雄")
            rarity = self.random.choice(options)
        rarity = _RARITIES.get(rarity, rarity)
        pool = [s for s in available if self.repo.get_augment(s.augment_id).rarity == rarity]
        if len(pool) < 3:
            raise ValueError("该稀有度的真实海克斯样本不足三张")
        pool.sort(key=lambda s: smoothed_win_rate(s.wins, s.games, hero.win_rate))
        n = len(pool) // 3
        picks = [self.random.choice(group).augment_id for group in (pool[:n], pool[n:-n], pool[-n:])]
        self.random.shuffle(picks)
        return tuple(picks)

    def _equipment(self, hid: int) -> tuple[int, ...]:
        return first_core_items(self.repo, hid) or tuple(i.item_id for i in self.repo.get_hero_items(hid)[:3])

    def live_match(
        self, hero_id: int | None = None, scenario: str = "mixed", augment_ids: tuple[int, ...] = (),
    ) -> LiveMatchState:
        """重法术、重坦、高回复或混合场景。两队各五名英雄，击杀数与对方死亡数对应。"""
        scenario = _SCENARIOS.get(scenario, scenario)
        if scenario not in _SCENARIOS.values():
            raise ValueError("演练场景应为重AP、重坦、高治疗或混合")
        heroes = self.repo.list_heroes()
        if hero_id is None:
            hero_id = self.random.choice(heroes).hero_id
        if len(heroes) < 10 or not self.repo.get_hero(hero_id):
            raise ValueError("当前分段缺少演练所需的英雄")
        pool = [h for h in heroes if h.hero_id != hero_id]
        self.random.shuffle(pool)
        enemies = []
        roles = ["ap", "ap", "ap", "tank", "tank"] if scenario == "mixed" else [scenario] * 5
        for role in roles:
            if role == "ap":
                hero = next((h for h in pool if prefers_magic(h.tags) and "Tank" not in h.tags), pool[0])
            elif role == "tank":
                hero = next((h for h in pool if "Tank" in h.tags), pool[0])
            else:
                hero = next((h for h in pool if h.en_key in {"Swain", "DrMundo", "Trundle", "Vladimir"}
                             or "Marksman" in h.tags), pool[0])
            enemies.append(hero)
            pool.remove(hero)

        def player(hid: int, index: int) -> LivePlayerState:
            picked = tuple(a.augment_id for a in self.repo.get_normal_hero_augments(hid)[:2])
            if index == 0 and augment_ids:
                picked = tuple(dict.fromkeys(augment_ids))
            if not index:
                initial = LiveMatchState(LivePlayerState(hid, augment_ids=picked))
                items = build_advice(self.repo, initial, None).core_items[:2]
            else:
                items = self._equipment(hid)
            if index >= 5 and (scenario == "healing" or (scenario == "mixed" and index in (6, 8))):
                tags = self.repo.get_hero(hid).tags
                healing = 4633 if prefers_magic(tags) else 3065 if "Tank" in tags else 3072
                if self.repo.get_item(healing) and healing not in items:
                    items = (*items[:2], healing)
            dead = index in (2, 7)
            return LivePlayerState(
                hero_id=hid, level=self.random.randint(11, 16), item_ids=items,
                augment_ids=picked,
                kills=kills[index], deaths=kills[(index + 5) % 10], assists=self.random.randint(5, 15),
                is_dead=dead, respawn_timer=self.random.randint(4, 22) if dead else 0,
                summoner_name=f"演练玩家{index + 1}",
            )

        kills = [self.random.randint(3, 12) for _ in range(10)]
        return LiveMatchState(
            player=player(hero_id, 0), elapsed_seconds=self.random.randint(720, 1050),
            allies=tuple(player(h.hero_id, i) for i, h in enumerate(pool[:4], 1)),
            enemies=tuple(player(h.hero_id, i) for i, h in enumerate(enemies, 5)),
            game_mode="ARAM",
        )

    def end_of_game(self, match: LiveMatchState | None = None, *, won: bool = True) -> PersonalMatchRecord:
        match = match or self.live_match()
        return PersonalMatchRecord(
            match_id=f"demo-{uuid4().hex}", played_at=datetime.now().astimezone(),
            patch=self.repo.meta.patch, player=match.player, won=won,
            duration_seconds=int(match.elapsed_seconds), band=self.repo.band, notes="模拟演练",
        )

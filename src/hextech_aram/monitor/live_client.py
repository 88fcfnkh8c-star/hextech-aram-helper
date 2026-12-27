"""只读获取本机 Live Client Data，解析局内双方的英雄、装备与战况。"""

import requests

from ..data.repository import DataRepository
from ..models import LiveMatchState, LivePlayerState
from ._local import get_json, integer, local_session, optional_seconds, read_ids, rows, seconds


def _name_key(value: str) -> str:
    # 英文显示名可能带空格、连字符或撇号，内部名则可能带本地化前缀。
    text = value.casefold().removeprefix("game_character_displayname_")
    return "".join(char for char in text if char.isalnum())


def _riot_id(player: dict) -> str:
    name, tag = player.get("riotIdGameName"), player.get("riotIdTagLine")
    if name and tag:
        return f"{name}#{tag}"
    return str(player.get("riotId") or name or player.get("summonerName") or "")


def _active_player(active: dict, players: list[dict]) -> dict | None:
    # 游戏名可重复，先按完整身份匹配，只有唯一命中才接受旧版名称。
    identity = _riot_id(active).strip().casefold()
    name, _, tag = identity.partition("#")
    if not name:
        return None
    if tag:
        exact = [row for row in players if _riot_id(row).strip().casefold() == identity]
        if exact:
            return exact[0] if len(exact) == 1 else None
    # 无标签时必须一起计入有标签和无标签的同名玩家，避免把唯一的裸名误认成本机。
    matches = [row for row in players if any(
        str(value or "").strip().partition("#")[0].casefold() == name
        for value in (_riot_id(row), row.get("summonerName"), row.get("riotIdGameName"))
    )]
    if tag and any(_riot_id(row).partition("#")[2] for row in matches):
        return None
    return matches[0] if len(matches) == 1 else None


def game_id(data: dict) -> str:
    value = data.get("gameId") or data.get("gameID") or data.get("matchId") or data.get("match_id")
    if type(value) in (int, str) and str(value).strip() not in ("", "0"):
        return str(value).strip()
    return ""


def game_mode(data: dict) -> str:
    """实时与结算两种响应共用模式识别。旧客户端可能仅提供队列编号。"""
    game = data.get("gameData")
    if not isinstance(game, dict):
        game = {}
    for source in (game, data):
        value = source.get("gameMode") or source.get("game_mode") or source.get("gameModeName")
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    # https://static.developer.riotgames.com/docs/lol/queues.json
    queue = integer(game.get("queueId") or data.get("queueId") or data.get("queueID") or data.get("queue"))
    if queue == 2400:
        return "KIWI"
    if queue in (100, 450, 720):
        return "ARAM"
    if queue in (400, 420, 430, 440, 480, 490, 700):
        return "CLASSIC"
    queue_type = game.get("queueType") or data.get("queueType")
    if isinstance(queue_type, str) and queue_type.strip():
        return queue_type.strip().upper()
    return f"队列 {queue}" if queue > 0 else ""


def is_other_mode(mode: str) -> bool:
    # 保留无模式信息的旧版摘要；明确给出模式时仅自动记录大乱斗系列。
    name = mode.strip().upper().replace("-", "_").replace(" ", "_")
    return bool(name) and not (name.startswith(("ARAM", "KIWI", "HEXTECH_ARAM", "HEXTECHARAM"))
                               or "大乱斗" in name)


class LiveClientMonitor:
    def __init__(self, repo: DataRepository, session: requests.Session | None = None,
                 *, timeout: float = 0.6):
        self.session = session or local_session()
        self.timeout = timeout
        self.repo = repo
        self.observed_mode = ""
        self.observed_game_id = ""
        self.game_time_known = True
        self.received_data = False
        self._names: dict[str, int] = {}
        self._version = None

    def _hero_id(self, row: dict) -> int:
        champion_id = integer(row.get("championId"))
        if champion_id > 0:
            return champion_id
        bundle = self.repo.bundle
        if self._version is not bundle:
            # 同步线程可随时切换快照。统计、完整静态资料与缓存标识必须来自同一份数据。
            champions = bundle.bands["all"].heroes | bundle.champions
            names = {
                _name_key(name): hero_id
                for hero_id, hero in champions.items()
                for name in (hero.name, hero.title, hero.en_key) if name
            }
            for alias, internal in (("Wukong", "MonkeyKing"), ("Nunu & Willump", "Nunu"),
                                    ("Renata Glasc", "Renata")):
                if (known := names.get(_name_key(internal))) is not None:
                    names[_name_key(alias)] = known
            self._names = names
            self._version = bundle
        for key in ("rawChampionName", "championName"):
            name = row.get(key)
            if isinstance(name, str) and (hero_id := self._names.get(_name_key(name))):
                return hero_id
        return 0

    def _player(self, row: dict) -> LivePlayerState:
        scores = row.get("scores")
        if not isinstance(scores, dict):
            scores = {}
        return LivePlayerState(
            hero_id=self._hero_id(row), summoner_name=_riot_id(row),
            level=max(1, integer(row.get("level"))),
            item_ids=read_ids(row.get("items"), "itemID"),
            augment_ids=read_ids(row.get("augmentIds", row.get("augments")), "augmentId"),
            kills=max(0, integer(scores.get("kills"))),
            deaths=max(0, integer(scores.get("deaths"))),
            assists=max(0, integer(scores.get("assists"))),
            is_dead=bool(row.get("isDead")), respawn_timer=seconds(row.get("respawnTimer")),
        )

    def parse_allgamedata(self, data: dict) -> LiveMatchState | None:
        players = rows(data.get("allPlayers"))
        active = data.get("activePlayer")
        me = _active_player(active, players) if isinstance(active, dict) else None
        if not me or not me.get("team"):
            return None
        player = self._player(me)
        if not player.hero_id:
            return None
        allies, enemies = [], []
        for row in players:
            if row is me or not row.get("team"):
                continue
            team = allies if row["team"] == me["team"] else enemies
            team.append(self._player(row))
        game = data.get("gameData")
        if not isinstance(game, dict):
            game = {}
        elapsed = optional_seconds(game.get("gameTime"))
        self.game_time_known = elapsed is not None
        return LiveMatchState(
            player=player, elapsed_seconds=elapsed or 0.0,
            game_mode=game_mode(data), game_id=game_id(game) or game_id(data),
            allies=tuple(allies), enemies=tuple(enemies),
        )

    def _read_data(self) -> dict | None:
        _, data = get_json(self.session, 2999, "/liveclientdata/allgamedata", self.timeout)
        return data if isinstance(data, dict) else None

    def is_connected(self) -> bool:
        """即使尚未映射到本机英雄，也能独立诊断 2999 接口。"""
        return self._read_data() is not None

    def poll_once(self) -> LiveMatchState | None:
        data = self._read_data()
        self.received_data = data is not None
        if data is None:
            self.observed_mode = ""
            self.observed_game_id = ""
            return None
        live = self.parse_allgamedata(data)
        # 即使同名歧义导致无法定位玩家，仍保留明确的非大乱斗模式，供结算过滤。
        self.observed_mode = live.game_mode if live else game_mode(data)
        game = data.get("gameData")
        self.observed_game_id = (game_id(game) if isinstance(game, dict) else "") or game_id(data)
        return live
